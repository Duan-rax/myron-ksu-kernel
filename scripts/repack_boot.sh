#!/system/bin/sh
# ==============================================================================
# Safe boot.img repacker for GKI 6.12 (Android 16/17, header v4)
#
# Usage (on-device via adb shell su or Linux host with magiskboot):
#   sh repack_boot.sh <stock_boot.img> <new_Image> [output_boot.img]
#
# Why this script exists:
#   `magiskboot unpack` on GKI 6.12 raw ARM64 `Image` can false-positive match
#   an FDT magic sequence inside the kernel binary and split it into `kernel` +
#   `kernel_dtb`. Leaving that stale `kernel_dtb` behind when repacking produces
#   a corrupted boot image. Removing `kernel_dtb` before `magiskboot repack`
#   preserves the exact raw GKI `Image` byte-for-byte.
# ==============================================================================

set -eu

if [ "$#" -lt 2 ] || [ "$#" -gt 3 ]; then
  echo "Usage: $0 <stock_boot.img> <new_Image> [output_boot.img]" >&2
  exit 1
fi

STOCK_BOOT="$1"
NEW_IMAGE="$2"
OUT_BOOT="${3:-new-boot.img}"

if [ ! -f "$STOCK_BOOT" ]; then
  echo "[ERROR] Stock boot image not found: $STOCK_BOOT" >&2
  exit 1
fi

if [ ! -f "$NEW_IMAGE" ]; then
  echo "[ERROR] New kernel Image not found: $NEW_IMAGE" >&2
  exit 1
fi

MAGISKBOOT=""
for candidate in \
  "${MAGISKBOOT_BIN:-}" \
  "$(command -v magiskboot 2>/dev/null || true)" \
  "/data/adb/ksu/bin/magiskboot" \
  "/data/adb/magisk/magiskboot"; do
  if [ -n "$candidate" ] && [ -x "$candidate" ]; then
    MAGISKBOOT="$candidate"
    break
  fi
done

if [ -z "$MAGISKBOOT" ]; then
  echo "[ERROR] magiskboot binary not found. Set MAGISKBOOT_BIN=/path/to/magiskboot." >&2
  exit 1
fi

ORIG_PWD="$(pwd)"
case "$OUT_BOOT" in
  /*) OUT_BOOT_ABS="$OUT_BOOT" ;;
  *) OUT_BOOT_ABS="$ORIG_PWD/$OUT_BOOT" ;;
esac

WORKDIR="$(mktemp -d 2>/dev/null || echo "/tmp/repack_boot_$$")"
mkdir -p "$WORKDIR"
trap 'rm -rf "$WORKDIR"' EXIT

cp "$STOCK_BOOT" "$WORKDIR/stock_boot.img"
cp "$NEW_IMAGE" "$WORKDIR/new_Image"

cd "$WORKDIR"
echo "[1/4] Unpacking stock boot.img with $MAGISKBOOT ..."
"$MAGISKBOOT" unpack -h stock_boot.img

if [ -f kernel_dtb ]; then
  echo "[2/4] Removing false-positive split kernel_dtb ..."
  rm -f kernel_dtb
fi

cp new_Image kernel
echo "[3/4] Repacking boot.img ..."
"$MAGISKBOOT" repack stock_boot.img out_boot.img

echo "[4/4] Verifying repacked kernel SHA256 ..."
mkdir -p verify_dir
cp out_boot.img verify_dir/
cd verify_dir
"$MAGISKBOOT" unpack -n out_boot.img >/dev/null 2>&1 || "$MAGISKBOOT" unpack out_boot.img >/dev/null 2>&1
if [ -f kernel_dtb ]; then
  cat kernel kernel_dtb > extracted_image
else
  cp kernel extracted_image
fi

ORIG_SHA="$(sha256sum "$WORKDIR/new_Image" | awk '{print $1}')"
PACKED_SHA="$(sha256sum extracted_image | awk '{print $1}')"

if [ "$ORIG_SHA" != "$PACKED_SHA" ]; then
  echo "[ERROR] Kernel SHA256 mismatch after repack!" >&2
  echo "  Expected: $ORIG_SHA" >&2
  echo "  Actual:   $PACKED_SHA" >&2
  exit 1
fi

cd "$ORIG_PWD"
cp "$WORKDIR/out_boot.img" "$OUT_BOOT_ABS"
echo "[OK] Repacked boot image verified and written to: $OUT_BOOT_ABS"
echo "     Kernel SHA256: $PACKED_SHA"
