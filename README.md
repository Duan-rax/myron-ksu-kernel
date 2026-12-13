# myron-ksu-kernel

专为 **Redmi K90 Pro Max (`myron`) / POCO F8 Ultra EEA (`25102PCBEG`)** 打造的个人自动化 **GKI 2.0 (`android16-6.12`)** 内核维护仓库。
同时面向当前 **HyperOS EEA** 日用，以及未来可能迁移到的 **类原生 ROM（LineageOS / crDroid 等 GKI 6.12 系统）**，管理器固定跟踪 **官方 KernelSU (`tiann/KernelSU`)**。

## 默认功能栈

| 组件 | 上游来源 | 默认配置 |
| --- | --- | --- |
| GKI 基础内核 | `android.googlesource.com/kernel/manifest` | `common-android16-6.12-2026-03` |
| Root 方案 | `tiann/KernelSU` (`main`) | 官方最新版，自动计算 `KSU_VERSION` |
| 隐藏框架 | `simonpunk/susfs4ksu` (`gki-android16-6.12`) | 自动扫描并启用 Kconfig 中全部非 Debug 的 `CONFIG_KSU_SUSFS_*` 开关 + 6.12 官方兼容自动修复 |
| 基带保护 | `vc-teahouse/Baseband-guard` (`main`) | 启用 `CONFIG_BBG=y` 并注入 LSM 顺序 |
| 网络优化 | 内核原生特性 | TCP BBR（默认）+ FQ/FQ_CODEL + IPSet + IPv6 NAT/Masquerade |
| 关键 6.12 修复 | 内置脚本自动处理 | 强制移除 `protected_module_names_list` 与 `abi_gki_protected_exports`，避免原厂 `rfkill.ko`（Wi-Fi/蓝牙/音频/震动马达）加载失败 |

## 自动化机制

1. **每周自动上游检查（`.github/workflows/check-upstream.yml`）**
   - 每周一北京时间 04:00（周日 20:00 UTC）通过 `git ls-remote` 检查 `GKI manifest`、`tiann/KernelSU`、`simonpunk/susfs4ksu`、`vc-teahouse/Baseband-guard` 的最新提交。
   - **仅当上游出现新提交时** 才会自动触发完整编译与 GitHub Release；若上游无更新则直接跳过。
   - 只有在编译成功且通过 `scripts/verify_image.py` 强门禁校验后，才会把最新提交 SHA 写回 `upstream-state.json`。若某次编译失败，下次运行会自动重试，不会漏掉更新。
2. **手动触发编译（`.github/workflows/build.yml`）**
   - 随时可在 GitHub Actions 页面点击 **Run workflow** 手动编译，并支持临时覆盖 GKI 月度分支、版本伪装串、构建时间等参数。
3. **产物强门禁校验（`scripts/verify_image.py`）与自动清理**
   - 每次编译完成后自动校验 ARM64 魔数、内核横幅、**严禁出现 `exports protected symbol`**、以及 KSU / SuSFS / Baseband-guard / BBR 符号，不通过绝不发布 Release。
   - Release 随包附带实际编译的 `ksu.fragment` 配置清单快照，并按 `config/myron.env` 中的 `KEEP_RELEASES` 自动保留最近 N 个自动版本（手动 Tag 不会被清理）。

## 日常维护指南

所有核心配置集中在 [`config/myron.env`](config/myron.env)：

### 1. HyperOS EEA 系统 OTA 升级后
升级系统后，在手机终端查看原厂新内核信息：
```bash
uname -r   # 例: 6.12.69-android16-6-g0a1dc0413ec7-ab16271006-4k
uname -v   # 例: #1 SMP PREEMPT Sat Sep  5 12:19:39 UTC 2026
```
然后修改 `config/myron.env` 中的三项并提交：
- `OS_PATCH_LEVEL`（如升级到了更新的 GKI 月度分支，例如 `2026-04`）
- `KERNEL_LOCALVERSION`（`uname -r` 去掉开头的 `6.12.x`）
- `KBUILD_BUILD_TIMESTAMP`（`uname -v` 去掉开头的 `#1 SMP PREEMPT `）

提交后手动运行一次 `Build Myron GKI Kernel` 即可生成与新系统完全对齐的内核。

### 2. 未来切换为类原生 ROM（LineageOS / crDroid 等）
- **刷机零改动**：Release 产出的 `*-AnyKernel3.zip` 同时兼容 HyperOS 与 GKI 6.12 类原生 ROM。
- **是否伪装版本串**：如果不想伪装原厂 HyperOS 内核版本串，可将 `config/myron.env` 中的 `KERNEL_LOCALVERSION` 和 `KBUILD_BUILD_TIMESTAMP` 留空（或在手动触发时分别填 `auto` 和 `now`），脚本会自动生成标准 GKI 后缀与实时 UTC 时间。
- **注意**：切换类原生后，只需重新确认当前 ROM 的 `init_boot` 为原厂/干净状态，直接通过 AnyKernel3 刷入最新内核即可保留官方 KernelSU + SuSFS。

## 刷入方式

### 方式一：AnyKernel3（推荐，最省心）
从 [Releases](../../releases) 下载最新 `myron-*-AnyKernel3.zip`，使用 **Kernel Flasher** / **Horizon Kernel Flasher** 直接刷入即可（不会改动 `init_boot`）。

### 方式二：手动打包 `boot.img` + Fastboot 刷入
若需要裸刷 `boot.img`，请使用仓库内置的 [`scripts/repack_boot.sh`](scripts/repack_boot.sh)（自动移除 GKI 6.12 `magiskboot unpack` 误拆分的 `kernel_dtb` 并校验打包后的内核 SHA256）：

```bash
sh scripts/repack_boot.sh stock_boot.img Image new-boot.img
```

然后在 Fastboot 下刷入当前激活槽位（例如 `_b`）：
```bash
fastboot flash boot_b new-boot.img
fastboot reboot
```

## 目录结构

```text
.
├── config/myron.env                     # 设备与内核核心参数配置
├── upstream-state.json                  # 上次成功构建的上游 commit 记录（自动维护）
├── docs/device-setup/                   # 脱敏版手机端 SuSFS / HyperOS 调优模板与迁移备忘
├── scripts/
│   ├── patch_kernel.sh                  # KSU + SuSFS + BBG + 网络 + BUILD.bazel 补丁主脚本
│   ├── fix_official_susfs_compat.py     # Official KSU main + SuSFS 6.12 源码兼容修复与校验
│   ├── verify_image.py                  # 编译产物自动校验门禁
│   └── repack_boot.sh                   # GKI 6.12 安全打包 boot.img 脚本
└── .github/workflows/
    ├── check-upstream.yml               # 每周自动检查上游更新并按需触发构建
    └── build.yml                        # Kleaf/Bazel 完整编译、校验与 Release 发布
```
