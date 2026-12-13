#!/usr/bin/env python3
"""Post-build verification gate for myron GKI 2.0 ARM64 kernel Image.

Checks:
1. Valid uncompressed ARM64 Linux kernel Image header (`ARM\\x64` at 0x38) and sane size.
2. Linux version banner matches expected localversion / build timestamp (if configured).
3. CRITICAL: Absent `exports protected symbol` string (prevents CONFIG_MODULE_SIG_PROTECT
   from blocking stock vendor modules like rfkill.ko -> Wi-Fi/BT/audio/haptics failure).
4. Presence of expected feature strings (KernelSU, SuSFS, Baseband-guard, BBR).
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path


ARM64_MAGIC_OFFSET = 0x38
ARM64_MAGIC = b"ARM\x64"
MIN_IMAGE_SIZE_BYTES = 20 * 1024 * 1024  # 20 MiB


def extract_linux_banner(data: bytes) -> str:
    match = re.search(rb"Linux version [^\x00\r\n]{10,512}", data)
    if not match:
        return ""
    return match.group(0).decode("utf-8", errors="replace").strip()


def extract_susfs_version(data: bytes) -> str:
    match = re.search(rb"v[0-9]+\.[0-9]+\.[0-9]+[^\x00\r\n]{0,20}", data)
    # Prefer explicit susfs version strings near susfs markers
    for pat in (
        rb"susfs[^\x00\r\n]{0,40}?(v[0-9]+\.[0-9]+\.[0-9]+)",
        rb"(v[0-9]+\.[0-9]+\.[0-9]+)\x00[^\x00]{0,60}susfs",
    ):
        m = re.search(pat, data, re.IGNORECASE)
        if m:
            return m.group(1).decode("utf-8", errors="replace")
    return ""


def parse_bool(value: str) -> bool:
    return value.strip().lower() in ("1", "true", "yes", "y", "on")


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify built GKI ARM64 kernel Image.")
    parser.add_argument("image", type=Path, help="Path to uncompressed ARM64 Image")
    parser.add_argument(
        "--expect-localversion",
        default="",
        help="Substring expected in Linux version banner (e.g. -android16-6-...-4k)",
    )
    parser.add_argument(
        "--expect-timestamp",
        default="",
        help="Build timestamp expected in Linux version banner",
    )
    parser.add_argument(
        "--expect-susfs",
        default="true",
        help="Whether SuSFS must be present in Image (true/false)",
    )
    parser.add_argument(
        "--expect-bbg",
        default="true",
        help="Whether Baseband-guard must be present in Image (true/false)",
    )
    parser.add_argument(
        "--expect-bbr",
        default="true",
        help="Whether TCP BBR must be present in Image (true/false)",
    )
    parser.add_argument(
        "--github-output",
        type=Path,
        default=None,
        help="Optional path to GITHUB_OUTPUT file to emit parsed banner metadata",
    )
    args = parser.parse_args()

    image_path: Path = args.image
    if not image_path.is_file():
        print(f"[FAIL] Image not found: {image_path}", file=sys.stderr)
        return 1

    data = image_path.read_bytes()
    size = len(data)
    errors: list[str] = []

    print(f"=== Verifying Kernel Image: {image_path} ===")
    print(f"File size: {size:,} bytes ({size / (1024 * 1024):.2f} MiB)")

    # 1. ARM64 header magic & size
    if size < MIN_IMAGE_SIZE_BYTES:
        errors.append(f"Image size too small ({size} bytes < {MIN_IMAGE_SIZE_BYTES} bytes)")

    magic = data[ARM64_MAGIC_OFFSET : ARM64_MAGIC_OFFSET + 4]
    if magic != ARM64_MAGIC:
        errors.append(f"Invalid ARM64 Image magic at 0x38: {magic!r} (expected {ARM64_MAGIC!r})")
    else:
        print("ARM64 magic: OK (ARM\\x64)")

    # 2. Linux version banner
    banner = extract_linux_banner(data)
    if not banner:
        errors.append("Linux version banner not found in Image")
    else:
        print(f"Banner: {banner}")
        if args.expect_localversion and args.expect_localversion not in banner:
            errors.append(
                f"Expected localversion '{args.expect_localversion}' not found in banner: {banner}"
            )
        if args.expect_timestamp and args.expect_timestamp not in banner:
            errors.append(
                f"Expected build timestamp '{args.expect_timestamp}' not found in banner: {banner}"
            )

    # 3. CRITICAL: Protected module exports check (rfkill / Wi-Fi / BT / Audio / AGM haptics)
    has_protected_exports = b"exports protected symbol" in data
    print(f"Has exports protected symbol: {has_protected_exports}")
    if has_protected_exports:
        errors.append(
            "CRITICAL: Image contains 'exports protected symbol' "
            "(protected_module_names_list / abi_gki_protected_exports was not stripped). "
            "This breaks vendor modules like rfkill.ko (Wi-Fi/BT/Audio/Haptics)!"
        )

    # 4. Feature presence checks
    has_ksu = b"kernelsu" in data or b"ksu_su_compat" in data
    print(f"Has KernelSU: {has_ksu}")
    if not has_ksu:
        errors.append("KernelSU symbols/strings not found in Image")

    expect_susfs = parse_bool(args.expect_susfs)
    has_susfs = b"susfs" in data and b"susfs_init" in data
    print(f"Has SuSFS: {has_susfs} (expected={expect_susfs})")
    if expect_susfs and not has_susfs:
        errors.append("SuSFS strings not found in Image")

    expect_bbg = parse_bool(args.expect_bbg)
    has_bbg = b"baseband_guard" in data
    print(f"Has Baseband-guard: {has_bbg} (expected={expect_bbg})")
    if expect_bbg and not has_bbg:
        errors.append("Baseband-guard ('baseband_guard') not found in Image")

    expect_bbr = parse_bool(args.expect_bbr)
    has_bbr = b"tcp_bbr" in data or b"bbr_init" in data or b"\x00bbr\x00" in data
    print(f"Has TCP BBR: {has_bbr} (expected={expect_bbr})")
    if expect_bbr and not has_bbr:
        errors.append("TCP BBR strings not found in Image")

    # Parse kernel release string (e.g. 6.12.69-android16-6-...)
    kernel_release = ""
    if banner:
        m = re.match(r"Linux version (\S+)", banner)
        if m:
            kernel_release = m.group(1)

    if args.github_output:
        with args.github_output.open("a", encoding="utf-8") as fh:
            fh.write(f"kernel_banner={banner}\n")
            fh.write(f"kernel_release={kernel_release}\n")

    if errors:
        print("\n=== VERIFICATION FAILED ===", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print("\n=== VERIFICATION PASSED ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
