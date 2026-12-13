# 手机端脱敏调优模板（HyperOS EEA / 未来类原生 ROM）

本目录仅存放**不含任何个人隐私、序列号或个人应用清单**的通用调优模板，方便以后双清重装系统或迁移到类原生 ROM 时快速还原内核配套环境。

## 文件说明

| 文件 | 推荐部署路径 | 适用系统 | 作用 |
| --- | --- | --- | --- |
| [`susfs_config.template.sh`](susfs_config.template.sh) | `/data/adb/susfs4ksu/config.sh` | HyperOS EEA & 类原生 | SuSFS 精简稳定配置模板（不开多余高风险开关） |
| [`susfs_myron_tuning.sh`](susfs_myron_tuning.sh) | `/data/adb/boot-completed.d/susfs_myron_tuning.sh` | HyperOS EEA & 类原生 | 开机后自动启用 SuSFS v2.4+ `priority_uid_filter` |
| [`audio_lowpower_clean.sh`](audio_lowpower_clean.sh) | `/data/adb/post-fs-data.d/audio_lowpower_clean.sh` | **仅 HyperOS** | 用空常规文件替代 `/dev/null` 绑定覆盖 `/odm/etc/audio/audio_lowpower_app_list.xml`，避免异常挂载点检测 |

## HyperOS EEA vs 类原生 ROM 差异备忘

1. **SuSFS 开关差异（`susfs_config.template.sh`）**
   - **HyperOS EEA**：保持 `hide_cusrom=0`、`hide_gapps=0`、`spoof_uname=0`（内核编译期已伪装原厂版本串，无需运行期二次伪装）。
   - **切换为类原生 ROM（LineageOS / crDroid 等）后**：
     - 如需隐藏类原生特征，可按需将 `hide_cusrom=1`（视检测情况再决定是否开 `hide_gapps`）；
     - 不再需要 `audio_lowpower_clean.sh`，直接删除即可；
     - 在仓库 `config/myron.env` 中可将 `KERNEL_LOCALVERSION` 与 `KBUILD_BUILD_TIMESTAMP` 留空，恢复标准 GKI 横幅。

2. **权限与部署示例（在手机 Root 终端执行）**
   ```sh
   chmod 755 /data/adb/boot-completed.d/susfs_myron_tuning.sh
   # 仅 HyperOS 需要：
   chmod 755 /data/adb/post-fs-data.d/audio_lowpower_clean.sh
   ```

3. **日常隐藏搭配原则（通用备忘）**
   - **KernelSU 管理器**：启用默认卸载模块（Umount modules by default），只给明确需要 Root 的应用授权，尽量保持 `init_boot` 为原厂干净镜像。
   - **应用列表隐藏（如 HMA-OSS）**：对需要隐藏 Root/工具类应用的宿主启用黑名单模板，并按需勾选无障碍服务过滤（不要对系统框架/系统界面过度 hook）。
   - **开发者选项**：正式检测或使用高敏感应用时关闭 USB 调试。
