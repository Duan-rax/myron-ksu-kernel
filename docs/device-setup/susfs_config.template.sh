# ==============================================================================
# SuSFS4KSU 精简稳定配置模板 (不含任何个人/设备信息)
# 目标路径: /data/adb/susfs4ksu/config.sh
# 原则: 仅开启经过验证、对日常稳定与隐藏真正有效的开关，避免盲目全开。
# ==============================================================================

# 调试日志（日用建议 0 减少内核日志痕迹；排查问题时可临时改为 1）
susfs_log=0

# Official KernelSU 模式下保持禁用旧版 sus_su
sus_su=-1
sus_su_active=2

# --- 核心隐藏开关（HyperOS EEA & 类原生通用推荐） ---
# 对非 Root 进程隐藏可疑挂载点
hide_sus_mnts_for_all_or_non_su_procs=1
# 隐藏循环设备（loop mount）痕迹
hide_loops=1
# 伪装 cmdline/bootconfig 中的解锁状态标记
spoof_cmdline=1
# 清理 Zygote 隔离服务中的残留挂载
umount_for_zygote_iso_service=1
# 伪装 AVC 拒绝日志
avc_log_spoofing=1

# --- 视 ROM 类型按需开启的开关 ---
# HyperOS EEA 保持 0；未来切换为 LineageOS/crDroid 等类原生 ROM 时可改为 1
hide_cusrom=0
hide_vendor_sepolicy=0
hide_compat_matrix=0
hide_gapps=0
hide_revanced=0

# 本仓库内核已在编译期对齐横幅与时间戳，运行期无需重复 spoof_uname
spoof_uname=0
kernel_version='default'
kernel_build='default'

# 其他保持保守默认，避免与 Zygisk Next / KSU 自带 umount 冲突
force_hide_lsposed=0
auto_try_umount=0
skip_legit_mounts=0
emulate_vold_app_data=0
disable_webui_bin_update=1
