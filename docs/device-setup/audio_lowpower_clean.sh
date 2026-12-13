#!/system/bin/sh
# ==============================================================================
# HyperOS 专属：干净屏蔽 /odm/etc/audio/audio_lowpower_app_list.xml
# 部署路径: /data/adb/post-fs-data.d/audio_lowpower_clean.sh (chmod 755)
#
# 相比直接 `mount --bind /dev/null ...`，绑定一个空常规文件可以避免字符设备
# 异常挂载特征，并允许 KernelSU / Zygisk Next 正常对非 Root 进程执行 umount。
# 注意：未来切换为类原生 ROM 时不需要此脚本，直接删除即可。
# ==============================================================================

TARGET="/odm/etc/audio/audio_lowpower_app_list.xml"
EMPTY_FILE="/data/adb/modules/.empty_audio_lowpower_app_list.xml"

[ -f "$TARGET" ] || exit 0

: > "$EMPTY_FILE"
chmod 0644 "$EMPTY_FILE"
chcon u:object_r:vendor_configs_file:s0 "$EMPTY_FILE" 2>/dev/null || true

mount --bind "$EMPTY_FILE" "$TARGET"
