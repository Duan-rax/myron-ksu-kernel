#!/system/bin/sh
# ==============================================================================
# SuSFS v2.4+ 启动后微调脚本
# 部署路径: /data/adb/boot-completed.d/susfs_myron_tuning.sh (chmod 755)
# 作用: 若当前内核与 ksu_susfs 二进制支持 priority_uid_filter，则自动启用。
# ==============================================================================

SUSFS_BIN=""
for p in /data/adb/ksu/bin/ksu_susfs /data/adb/modules/susfs4ksu/ksu_susfs; do
  if [ -x "$p" ]; then
    SUSFS_BIN="$p"
    break
  fi
done

[ -z "$SUSFS_BIN" ] && exit 0

if "$SUSFS_BIN" --help 2>&1 | grep -q 'set_priority_uid_filter'; then
  "$SUSFS_BIN" set_priority_uid_filter 1 >/dev/null 2>&1 || true
fi
