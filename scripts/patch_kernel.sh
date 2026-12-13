#!/usr/bin/env bash
# ==============================================================================
# Kernel patch & configuration orchestrator for myron GKI 2.0 (android16-6.12)
#
# Expected environment / arguments:
#   $1: KERNEL_ROOT (repo workspace containing common/, build/, tools/bazel)
#   $2: REPO_ROOT   (path to myron-ksu-kernel repository)
#   $3: DEPS_DIR    (directory containing cloned susfs4ksu/ and Baseband-guard/)
#   Config loaded from $REPO_ROOT/config/myron.env (overridable via env vars).
# ==============================================================================

set -euo pipefail

KERNEL_ROOT="$(cd "$1" && pwd)"
REPO_ROOT="$(cd "$2" && pwd)"
DEPS_DIR="$(cd "$3" && pwd)"
SCRIPT_DIR="$REPO_ROOT/scripts"

# Load defaults from config/myron.env without clobbering caller overrides
set -a
# shellcheck disable=SC1090
source "$REPO_ROOT/config/myron.env"
set +a

# Apply optional overrides passed from workflow_dispatch / workflow_call
ANDROID_VERSION="${OVERRIDE_ANDROID_VERSION:-$ANDROID_VERSION}"
KERNEL_VERSION="${OVERRIDE_KERNEL_VERSION:-$KERNEL_VERSION}"
OS_PATCH_LEVEL="${OVERRIDE_OS_PATCH_LEVEL:-$OS_PATCH_LEVEL}"
KERNEL_LOCALVERSION="${OVERRIDE_KERNEL_LOCALVERSION-$KERNEL_LOCALVERSION}"
KBUILD_BUILD_TIMESTAMP="${OVERRIDE_BUILD_TIMESTAMP-$KBUILD_BUILD_TIMESTAMP}"
ENABLE_SUSFS="${OVERRIDE_ENABLE_SUSFS:-$ENABLE_SUSFS}"
ENABLE_BBG="${OVERRIDE_ENABLE_BBG:-$ENABLE_BBG}"
ENABLE_NETWORKING="${OVERRIDE_ENABLE_NETWORKING:-$ENABLE_NETWORKING}"

DEFCONFIG="$KERNEL_ROOT/common/arch/arm64/configs/gki_defconfig"
if [ ! -f "$DEFCONFIG" ]; then
  echo "[ERROR] gki_defconfig not found at $DEFCONFIG" >&2
  exit 1
fi

# Snapshot clean stock defconfig so we can extract an exact Bazel fragment later
cp "$DEFCONFIG" "$DEFCONFIG.orig"

set_config_y() {
  local sym="$1"
  sed -i "/^# ${sym} is not set$/d; /^${sym}=/d" "$DEFCONFIG"
  echo "${sym}=y" >> "$DEFCONFIG"
}

set_config_val() {
  local sym="$1"
  local val="$2"
  sed -i "/^# ${sym} is not set$/d; /^${sym}=/d" "$DEFCONFIG"
  echo "${sym}=${val}" >> "$DEFCONFIG"
}

set_config_n() {
  local sym="$1"
  sed -i "/^# ${sym} is not set$/d; /^${sym}=/d" "$DEFCONFIG"
  echo "# ${sym} is not set" >> "$DEFCONFIG"
}

cd "$KERNEL_ROOT"

# ------------------------------------------------------------------------------
# 1. Official KernelSU integration
# ------------------------------------------------------------------------------
echo "=== [1/7] Integrating Official KernelSU ($KSU_BRANCH) ==="
curl -LSs "https://raw.githubusercontent.com/tiann/KernelSU/main/kernel/setup.sh" | bash -s "$KSU_BRANCH"

KSU_COMMIT_COUNT="$(git -C "$KERNEL_ROOT/KernelSU" rev-list --count HEAD)"
KSU_VERSION="$((30000 + KSU_COMMIT_COUNT))"
KSU_SHA="$(git -C "$KERNEL_ROOT/KernelSU" rev-parse HEAD)"
echo "[INFO] KernelSU HEAD=$KSU_SHA, KSU_VERSION=$KSU_VERSION"

for kb in "$KERNEL_ROOT/KernelSU/kernel/Kbuild" "$KERNEL_ROOT/KernelSU/kernel/Makefile"; do
  if [ -f "$kb" ]; then
    sed -i "s/DKSU_VERSION=16/DKSU_VERSION=${KSU_VERSION}/g" "$kb"
  fi
done

set_config_y CONFIG_KSU
set_config_y CONFIG_TMPFS_XATTR
set_config_y CONFIG_TMPFS_POSIX_ACL

# ------------------------------------------------------------------------------
# 2. SuSFS integration + Official 6.12 compatibility fix
# ------------------------------------------------------------------------------
SUSFS_VERSION="disabled"
SUSFS_SHA=""
if [ "$ENABLE_SUSFS" = "true" ]; then
  echo "=== [2/7] Integrating SuSFS ($SUSFS_BRANCH) ==="
  SUSFS_DIR="$DEPS_DIR/susfs4ksu"
  if [ ! -d "$SUSFS_DIR/kernel_patches" ]; then
    echo "[ERROR] susfs4ksu not found at $SUSFS_DIR" >&2
    exit 1
  fi
  SUSFS_SHA="$(git -C "$SUSFS_DIR" rev-parse HEAD)"

  cp -r "$SUSFS_DIR/kernel_patches/fs/"* "$KERNEL_ROOT/common/fs/"
  cp -r "$SUSFS_DIR/kernel_patches/include/linux/"* "$KERNEL_ROOT/common/include/linux/"

  # Extract SuSFS version string from header
  if [ -f "$KERNEL_ROOT/common/include/linux/susfs.h" ]; then
    SUSFS_VERSION="$(grep -E '^#define[[:space:]]+SUSFS_VERSION[[:space:]]+' "$KERNEL_ROOT/common/include/linux/susfs.h" | awk -F'"' '{print $2}' | head -n1 || echo "unknown")"
  fi
  echo "[INFO] SuSFS HEAD=$SUSFS_SHA, SUSFS_VERSION=$SUSFS_VERSION"

  # Patch KernelSU side (tolerate partial fuzz; fix_official_susfs_compat.py normalizes & validates)
  KSU_PATCH="$SUSFS_DIR/kernel_patches/KernelSU/10_enable_susfs_for_ksu.patch"
  if [ -f "$KSU_PATCH" ]; then
    WORK_KSU_PATCH="$DEPS_DIR/10_enable_susfs_for_ksu.work.patch"
    cp "$KSU_PATCH" "$WORK_KSU_PATCH"
    if [ ! -f "$KERNEL_ROOT/KernelSU/kernel/Makefile" ] && [ -f "$KERNEL_ROOT/KernelSU/kernel/Kbuild" ]; then
      sed -i 's|kernel/Makefile|kernel/Kbuild|g' "$WORK_KSU_PATCH"
    fi
    (
      cd "$KERNEL_ROOT/KernelSU"
      patch -p1 --forward --fuzz=3 < "$WORK_KSU_PATCH" || echo "[WARN] 10_enable_susfs_for_ksu.patch had partial rejects; will normalize via fix_official_susfs_compat.py"
    )
  fi

  # Patch GKI kernel side with safe default fuzz (avoid --fuzz=3 misplacing labels before '}')
  GKI_PATCH="$SUSFS_DIR/kernel_patches/50_add_susfs_in_gki-${ANDROID_VERSION}-${KERNEL_VERSION}.patch"
  if [ ! -f "$GKI_PATCH" ]; then
    echo "[ERROR] Missing GKI SuSFS patch: $GKI_PATCH" >&2
    exit 1
  fi
  (
    cd "$KERNEL_ROOT/common"
    patch -p1 --forward < "$GKI_PATCH" || echo "[WARN] Some hunks in $GKI_PATCH were rejected; running targeted 6.12 fallbacks..."
    rm -f *.rej fs/*.rej fs/*/*.rej kernel/*.rej mm/*.rej security/*/*.rej security/*/*/*.rej 2>/dev/null || true
  )

  # Targeted 6.12 kernel-side fallbacks & strict hook verification
  python3 - "$KERNEL_ROOT/common" <<'PY'
from pathlib import Path
import re
import sys

common = Path(sys.argv[1])

# 1. Ensure fs/exec.c includes <linux/susfs_def.h> if it references susfs helpers
exec_c = common / "fs/exec.c"
if exec_c.exists():
    text = exec_c.read_text(encoding="utf-8")
    if re.search(r"susfs_is_current_proc_(?:no_su|umounted)", text) and "#include <linux/susfs_def.h>" not in text:
        for anchor in ("#include <linux/dma-buf.h>\n", "#include <linux/ksm.h>\n"):
            if anchor in text:
                text = text.replace(
                    anchor,
                    anchor + "#ifdef CONFIG_KSU_SUSFS\n#include <linux/susfs_def.h>\n#endif\n",
                    1,
                )
                exec_c.write_text(text, encoding="utf-8")
                print("[PATCH] Injected <linux/susfs_def.h> into fs/exec.c")
                break

# 2. Ensure fs/proc/task_mmu.c handles show_smaps_rollup cleanly on 6.12.69 and has VMA_PAD_START
task_mmu = common / "fs/proc/task_mmu.c"
if task_mmu.exists():
    text = task_mmu.read_text(encoding="utf-8")
    original = text

    if re.search(r"\bVMA_PAD_START\s*\(", text) and not re.search(r"(?m)^\s*#\s*define\s+VMA_PAD_START(?:\s|\()", text):
        m = re.search(r'(?m)^#include\s+"internal\.h"\s*$', text)
        if m:
            fallback = "\n\n#ifndef VMA_PAD_START\n#define VMA_PAD_START(vma) ((vma)->vm_end)\n#endif"
            text = text[: m.end()] + fallback + text[m.end() :]
            print("[PATCH] Added VMA_PAD_START fallback macro to fs/proc/task_mmu.c")

    # Patch show_smaps_rollup for 6.12.69 loop layout if upstream patch hunk was rejected
    m_rollup = re.search(r"static int show_smaps_rollup\(struct seq_file \*m, void \*v\)\n\{.*?\nempty_set:", text, re.S)
    if m_rollup and "SUSFS_IS_INODE_SUS_MAP" not in m_rollup.group(0):
        body = m_rollup.group(0)
        old_gather = "\tdo {\n\t\tsmap_gather_stats(vma, &mss, 0);\n\t\tlast_vma_end = vma->vm_end;"
        new_gather = (
            "\tdo {\n"
            "#ifdef CONFIG_KSU_SUSFS_SUS_MAP\n"
            "\t\tif (!vma->vm_file || !(SUSFS_IS_INODE_SUS_MAP(file_inode(vma->vm_file))))\n"
            "#endif\n"
            "\t\t\tsmap_gather_stats(vma, &mss, 0);\n"
            "\t\tlast_vma_end = vma->vm_end;"
        )
        if old_gather in body:
            body = body.replace(old_gather, new_gather, 1)
            old_case12 = (
                "\t\t\tif (vma->vm_start >= last_vma_end) {\n"
                "\t\t\t\tsmap_gather_stats(vma, &mss, 0);\n"
                "\t\t\t\tlast_vma_end = vma->vm_end;\n"
                "\t\t\t\tcontinue;\n"
                "\t\t\t}"
            )
            new_case12 = (
                "\t\t\tif (vma->vm_start >= last_vma_end) {\n"
                "#ifdef CONFIG_KSU_SUSFS_SUS_MAP\n"
                "\t\t\t\tif (!vma->vm_file || !(SUSFS_IS_INODE_SUS_MAP(file_inode(vma->vm_file))))\n"
                "#endif\n"
                "\t\t\t\t\tsmap_gather_stats(vma, &mss, 0);\n"
                "\t\t\t\tlast_vma_end = vma->vm_end;\n"
                "\t\t\t\tcontinue;\n"
                "\t\t\t}"
            )
            body = body.replace(old_case12, new_case12, 1)
            old_case4 = (
                "\t\t\tif (vma->vm_end > last_vma_end) {\n"
                "\t\t\t\tsmap_gather_stats(vma, &mss, last_vma_end);\n"
                "\t\t\t\tlast_vma_end = vma->vm_end;\n"
                "\t\t\t}"
            )
            new_case4 = (
                "\t\t\tif (vma->vm_end > last_vma_end) {\n"
                "#ifdef CONFIG_KSU_SUSFS_SUS_MAP\n"
                "\t\t\t\tif (!vma->vm_file || !(SUSFS_IS_INODE_SUS_MAP(file_inode(vma->vm_file))))\n"
                "#endif\n"
                "\t\t\t\t\tsmap_gather_stats(vma, &mss, last_vma_end);\n"
                "\t\t\t\tlast_vma_end = vma->vm_end;\n"
                "\t\t\t}"
            )
            body = body.replace(old_case4, new_case4, 1)
            text = text[: m_rollup.start()] + body + text[m_rollup.end() :]
            print("[PATCH] Applied clean 6.12.69 SUS_MAP guard to show_smaps_rollup() in fs/proc/task_mmu.c")

    # Guard against C23 extension error: label immediately before '}'
    text = re.sub(
        r"(bypass_orig_flow:[ \t]*\n(?:#endif[^\n]*\n)?)(?=[ \t]*\})",
        r"\1\t\t;\n",
        text,
    )

    if text != original:
        task_mmu.write_text(text, encoding="utf-8")

# 3. Verify critical SuSFS hooks are present across core kernel files
required_hooks = [
    ("fs/open.c", "ksu_handle_faccessat"),
    ("fs/stat.c", "ksu_handle_stat"),
    ("fs/exec.c", "ksu_handle_execveat"),
    ("fs/namespace.c", "susfs"),
    ("fs/namei.c", "susfs"),
    ("fs/proc/task_mmu.c", "SUSFS_IS_INODE_SUS_MAP"),
]
for rel, marker in required_hooks:
    fp = common / rel
    if not fp.exists() or marker not in fp.read_text(encoding="utf-8"):
        raise SystemExit(f"[ERROR] Critical SuSFS hook '{marker}' missing in {rel} after patching!")
print("[OK] Verified all critical GKI SuSFS hooks")
PY

  # Run Official KSU + SuSFS 6.12 compatibility normalizer & strict validator
  python3 "$SCRIPT_DIR/fix_official_susfs_compat.py" "$KERNEL_ROOT"

  # Auto-discover and enable all boolean KSU_SUSFS* Kconfig symbols (excluding DEBUG)
  # so future upstream SuSFS features are automatically compiled in without editing scripts.
  python3 - "$KERNEL_ROOT/common/drivers/kernelsu/Kconfig" "$DEFCONFIG" <<'PY'
from pathlib import Path
import re
import sys

kconfig_path = Path(sys.argv[1])
defconfig_path = Path(sys.argv[2])

kconfig_text = kconfig_path.read_text(encoding="utf-8")

# Parse each config/menuconfig block in Kconfig
blocks = re.split(r"(?m)^(?=(?:menu)?config[ \t]+)", kconfig_text)
susfs_bool_symbols = []
for block in blocks:
    header = re.match(r"^(?:menu)?config[ \t]+(KSU_SUSFS[A-Za-z0-9_]*)\b", block)
    if not header:
        continue
    sym = header.group(1)
    if "DEBUG" in sym.upper():
        print(f"[INFO] Skipping debug SUSFS symbol: CONFIG_{sym}")
        continue
    # Only auto-enable boolean/tristate toggles (skip string/int/hex prompts)
    if re.search(r"(?m)^[ \t]+(?:bool|def_bool|tristate)\b", block):
        susfs_bool_symbols.append(sym)

# Guarantee baseline symbols are always included even if Kconfig structure changes
baseline = [
    "KSU_SUSFS",
    "KSU_SUSFS_SUS_PATH",
    "KSU_SUSFS_SUS_MOUNT",
    "KSU_SUSFS_SUS_KSTAT",
    "KSU_SUSFS_SPOOF_UNAME",
    "KSU_SUSFS_ENABLE_LOG",
    "KSU_SUSFS_HIDE_KSU_SUSFS_SYMBOLS",
    "KSU_SUSFS_SPOOF_CMDLINE_OR_BOOTCONFIG",
    "KSU_SUSFS_OPEN_REDIRECT",
    "KSU_SUSFS_SUS_MAP",
]
ordered = []
for sym in baseline + susfs_bool_symbols:
    if sym not in ordered:
        ordered.append(sym)

lines = defconfig_path.read_text(encoding="utf-8").splitlines()
for sym in ordered:
    cfg = f"CONFIG_{sym}"
    lines = [ln for ln in lines if not ln.startswith(f"{cfg}=") and ln != f"# {cfg} is not set"]
    lines.append(f"{cfg}=y")

defconfig_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
print(f"[INFO] Auto-enabled {len(ordered)} SUSFS Kconfig symbols: {', '.join('CONFIG_' + s for s in ordered)}")
PY
else
  echo "=== [2/7] SuSFS disabled, skipping ==="
fi

# ------------------------------------------------------------------------------
# 3. Baseband-guard integration
# ------------------------------------------------------------------------------
BBG_SHA=""
if [ "$ENABLE_BBG" = "true" ]; then
  echo "=== [3/7] Integrating Baseband-guard ($BBG_BRANCH) ==="
  (
    cd "$KERNEL_ROOT"
    curl -LSs "https://raw.githubusercontent.com/vc-teahouse/Baseband-guard/${BBG_BRANCH}/setup.sh" | bash
  )
  for bbg_git in "$KERNEL_ROOT/Baseband-guard" "$KERNEL_ROOT/common/security/baseband-guard"; do
    if [ -d "$bbg_git/.git" ]; then
      BBG_SHA="$(git -C "$bbg_git" rev-parse HEAD)"
      break
    fi
  done
  echo "[INFO] Baseband-guard HEAD=${BBG_SHA:-unknown}"
  set_config_y CONFIG_BBG

  # Insert baseband_guard into security/Kconfig LSM default order
  SEC_KCONFIG="$KERNEL_ROOT/common/security/Kconfig"
  python3 - "$SEC_KCONFIG" <<'PY'
from pathlib import Path
import re
import sys

path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
if "baseband_guard" in text:
    print("[OK] security/Kconfig already lists baseband_guard in LSM order")
    raise SystemExit(0)

pattern = re.compile(r'(config LSM\b.*?default\s+")([^"]+)(")', re.S)
match = pattern.search(text)
if not match:
    raise SystemExit(f"Could not find config LSM default string in {path}")

lsm_list = match.group(2)
if "selinux" in lsm_list:
    new_lsm = lsm_list.replace("selinux", "selinux,baseband_guard", 1)
else:
    new_lsm = f"{lsm_list},baseband_guard"

updated = text[:match.start(2)] + new_lsm + text[match.end(2):]
path.write_text(updated, encoding="utf-8")
print(f"[PATCH] Updated LSM order in {path}: {new_lsm}")
PY
else
  echo "=== [3/7] Baseband-guard disabled, skipping ==="
fi

# ------------------------------------------------------------------------------
# 4. Networking enhancements (BBR + IPSet + IPv6 NAT/Masquerade)
# ------------------------------------------------------------------------------
if [ "$ENABLE_NETWORKING" = "true" ]; then
  echo "=== [4/7] Enabling BBR + IPSet + IPv6 NAT networking options ==="
  for sym in \
    CONFIG_IP_SET \
    CONFIG_IP_SET_BITMAP_IP \
    CONFIG_IP_SET_BITMAP_IPMAC \
    CONFIG_IP_SET_BITMAP_PORT \
    CONFIG_IP_SET_HASH_IP \
    CONFIG_IP_SET_HASH_IPMARK \
    CONFIG_IP_SET_HASH_IPPORT \
    CONFIG_IP_SET_HASH_IPPORTIP \
    CONFIG_IP_SET_HASH_IPPORTNET \
    CONFIG_IP_SET_HASH_MAC \
    CONFIG_IP_SET_HASH_NET \
    CONFIG_IP_SET_HASH_NETIFACE \
    CONFIG_IP_SET_HASH_NETNET \
    CONFIG_IP_SET_HASH_NETPORT \
    CONFIG_IP_SET_HASH_NETPORTNET \
    CONFIG_IP_SET_LIST_SET \
    CONFIG_NETFILTER_XT_MATCH_ADDRTYPE \
    CONFIG_NETFILTER_XT_SET \
    CONFIG_IP6_NF_NAT \
    CONFIG_IP6_NF_TARGET_MASQUERADE \
    CONFIG_TCP_CONG_ADVANCED \
    CONFIG_TCP_CONG_BBR \
    CONFIG_DEFAULT_BBR \
    CONFIG_NET_SCH_FQ \
    CONFIG_NET_SCH_FQ_CODEL; do
    set_config_y "$sym"
  done
  set_config_val CONFIG_IP_SET_MAX 65534
  set_config_val CONFIG_DEFAULT_TCP_CONG '"bbr"'
else
  echo "=== [4/7] Networking enhancements disabled, skipping ==="
fi

# ------------------------------------------------------------------------------
# 5. Critical GKI 6.12 BUILD.bazel & ABI/protected exports cleanup
# ------------------------------------------------------------------------------
echo "=== [5/7] Stripping GKI strict ABI & protected_module_names_list ==="
python3 - "$KERNEL_ROOT/common/BUILD.bazel" <<'PY'
from pathlib import Path
import re
import sys

path = Path(sys.argv[1])
if not path.exists():
    raise SystemExit(f"BUILD.bazel not found: {path}")

text = path.read_text(encoding="utf-8")
removed = []

for attr in ("kmi_symbol_list_strict_mode", "protected_exports_list", "protected_module_names_list"):
    multi = re.compile(
        rf'^[ \t]*(?:"{attr}"\s*:|{attr}\s*=)\s*select\(\{{.*?\}}\),?[ \t]*\n?',
        re.M | re.S,
    )
    single = re.compile(
        rf'^[ \t]*(?:"{attr}"\s*:|{attr}\s*=)[^\n]*\n?',
        re.M,
    )
    text, count = multi.subn("", text)
    if count:
        removed.append(f"{attr}(select)")
    if single.search(text):
        if re.search(rf'^[ \t]*(?:"{attr}"\s*:|{attr}\s*=)[^\n]*select\(', text, re.M):
            raise SystemExit(f"BUILD.bazel: could not safely strip multiline {attr}")
        text, count = single.subn("", text)
        if count:
            removed.append(attr)
    if re.search(rf'^[ \t]*(?:"{attr}"\s*:|{attr}\s*=)', text, re.M):
        raise SystemExit(f"BUILD.bazel: residual {attr} remained after stripping")

if removed:
    path.write_text(text, encoding="utf-8")
print("[PATCH] BUILD.bazel stripped:", ", ".join(removed) if removed else "none needed")
PY

rm -rf "$KERNEL_ROOT/common/android/abi_gki_protected_exports_"*
sed -i '/check_defconfig/d' "$KERNEL_ROOT/common/build.config.gki" 2>/dev/null || true
sed -i 's/BUILD_SYSTEM_DLKM=1/BUILD_SYSTEM_DLKM=0/' "$KERNEL_ROOT/common/build.config.gki.aarch64" 2>/dev/null || true
sed -i '/MODULES_ORDER=android\/gki_aarch64_modules/d' "$KERNEL_ROOT/common/build.config.gki.aarch64" 2>/dev/null || true
sed -i '/KMI_SYMBOL_LIST_STRICT_MODE/d' "$KERNEL_ROOT/common/build.config.gki.aarch64" 2>/dev/null || true
sed -i '/stable_scmversion_cmd/s/-maybe-dirty//g' "$KERNEL_ROOT/build/kernel/kleaf/impl/stamp.bzl" 2>/dev/null || true
sed -i 's/echo "+"/echo ""/g' "$KERNEL_ROOT/common/scripts/setlocalversion" 2>/dev/null || true

# ------------------------------------------------------------------------------
# 6. Kernel version string & build timestamp spoofing
# ------------------------------------------------------------------------------
echo "=== [6/7] Configuring kernel banner & build timestamp ==="
CLEAN_VERSION="$(echo "$KERNEL_LOCALVERSION" | tr -d '[:space:]' | sed -E 's/^[0-9]+\.[0-9]+\.[0-9]+//')"
if [ -n "$CLEAN_VERSION" ]; then
  echo "[INFO] Applying localversion: $CLEAN_VERSION"
  perl -i -0777 -pe 's/(.*)echo "\$\{KERNELVERSION\}\$\{file_localversion\}\$\{config_localversion\}\$\{LOCALVERSION\}\$\{scm_version\}"/$1echo "\$\{KERNELVERSION\}'"${CLEAN_VERSION}"'"/s' "$KERNEL_ROOT/common/scripts/setlocalversion" 2>/dev/null || true
  sed -i "\$s|echo \"\$res\"|echo \"${CLEAN_VERSION}\"|" "$KERNEL_ROOT/common/scripts/setlocalversion" 2>/dev/null || true
  set_config_val CONFIG_LOCALVERSION "\"${CLEAN_VERSION}\""
  set_config_n CONFIG_LOCALVERSION_AUTO
else
  GHASH="$(git -C "$KERNEL_ROOT/common" rev-parse --verify HEAD | cut -c1-13)"
  BID="ab$((RANDOM % 90000000 + 10000000))"
  SUFFIX="-${ANDROID_VERSION}-5-g${GHASH}-${BID}"
  echo "[INFO] Auto-generated GKI suffix: $SUFFIX"
  perl -i -0777 -pe 's/(.*)echo "\$\{KERNELVERSION\}\$\{file_localversion\}\$\{config_localversion\}\$\{LOCALVERSION\}\$\{scm_version\}"/$1echo "\$\{KERNELVERSION\}'"${SUFFIX}"'\$\{config_localversion\}"/s' "$KERNEL_ROOT/common/scripts/setlocalversion" 2>/dev/null || true
fi

if [ -n "$KBUILD_BUILD_TIMESTAMP" ]; then
  DATESTR="$KBUILD_BUILD_TIMESTAMP"
else
  DATESTR="$(TZ='UTC' date +'%a %b %d %T %Z %Y')"
fi
echo "[INFO] Build timestamp: $DATESTR"

MKCOMPILE="$KERNEL_ROOT/common/scripts/mkcompile_h"
if [ -f "$MKCOMPILE" ]; then
  if grep -q 'UTS_VERSION=' "$MKCOMPILE"; then
    perl -pi -e "s{UTS_VERSION=\"\\\$\\\(.*?\\\)\"}{UTS_VERSION=\"#1 SMP PREEMPT $DATESTR\"}" "$MKCOMPILE"
  else
    perl -0777 -pi -e "s{cat <<EOF}{cat <<EOF\n#undef UTS_VERSION\n#define UTS_VERSION \"#1 SMP PREEMPT $DATESTR\" } unless /UTS_VERSION/" "$MKCOMPILE"
  fi
fi

# ------------------------------------------------------------------------------
# 7. Extract Bazel Kleaf defconfig fragment and restore stock gki_defconfig
# ------------------------------------------------------------------------------
echo "=== [7/7] Extracting Kleaf defconfig fragment ==="
FRAG="$KERNEL_ROOT/common/arch/arm64/configs/ksu.fragment"
diff "$DEFCONFIG.orig" "$DEFCONFIG" | grep '^>' | sed 's/^> //; s/^[[:space:]]*//' > "$FRAG" || true
cp "$DEFCONFIG.orig" "$DEFCONFIG"
rm -f "$DEFCONFIG.orig"

echo "--- ksu.fragment ---"
cat "$FRAG"
echo "--------------------"

# Emit metadata for CI workflow if requested
if [ -n "${GITHUB_ENV:-}" ]; then
  {
    echo "KSU_VERSION=${KSU_VERSION}"
    echo "KSU_SHA=${KSU_SHA}"
    echo "SUSFS_VERSION=${SUSFS_VERSION}"
    echo "SUSFS_SHA=${SUSFS_SHA}"
    echo "BBG_SHA=${BBG_SHA}"
    echo "EFFECTIVE_LOCALVERSION=${CLEAN_VERSION}"
    echo "EFFECTIVE_TIMESTAMP=${DATESTR}"
    echo "KBUILD_BUILD_TIMESTAMP=${DATESTR}"
    echo "KBUILD_BUILD_VERSION=1"
    echo "KBUILD_BUILD_USER=${KBUILD_BUILD_USER}"
    echo "KBUILD_BUILD_HOST=${KBUILD_BUILD_HOST}"
  } >> "$GITHUB_ENV"
fi

echo "=== Kernel patching & configuration complete ==="
