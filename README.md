# Xiaomi_Munch_Kernel — POCO F4 (munch) · BakaSU + SUSFS 2.3.0 + KPM

内核 **4.19.325**，基线 `NKRLabs/kernel_xiaomi_sm8250_mod@android15-lineage22-mod`。

| 组件 | 版本 / 来源 |
|---|---|
| Root | [BakaSU](https://github.com/Baka-SU/BakaSU) main，**SUSFS inline hook** |
| SUSFS | **v2.3.0**，4.19 修复版补丁（JackA1ltman/NonGKI_Kernel_Build_2nd，commit 锁定 `732feef`） |
| KPM | SukiSU_patch 的 `patch_linux` 编译后注入 Image |
| 工具链 | proton-clang 20210522 + aarch64-linux-gnu binutils |

## 为什么不能直接叠补丁

NKR 树自带的是 **SUSFS 1.5.7**，是在 commit `78717342f1` 里一次性塞进去的，改了 20+ 个核心文件。
直接打 2.3.0 的 4.19 补丁会大面积 reject。

所以流水线第一步就是 `scripts/revert_susfs.sh`：
把 `78717342f1` 的父提交 `2b79d7cc`（SUSFS 引入之前的干净态）里那些文件用 raw 取回来覆盖，
再删掉 1.5.7 独有的 `fs/susfs.c`、`include/linux/susfs*.h`，由 2.3.0 补丁重新生成。

## 为什么必须改 hook

BakaSU 的 `kernel/Kconfig` 里，hook 方式是**三选一的 choice**：

```
choice prompt "KernelSU Hooking Method"
    KSU_TRACEPOINT_HOOK / KSU_MANUAL_HOOK / KSU_SUSFS
```

`KSU_SUSFS` 就在 choice 内部（第 104 行，`endchoice` 在 113 行），所以同时开
`KSU_MANUAL_HOOK` 和 `KSU_SUSFS` 会因 choice 冲突被后者覆盖，
`olddefconfig` 会打印 `KSU_SUSFS changes choice state` 并丢掉 MANUAL。

选 `KSU_SUSFS` 后 BakaSU 就 include `kernel/tools/inline_hook_check.mk`，
它硬检查下面这套符号（缺一个 `$(error)`），并明确禁止旧符号：

| 位置 | 要求 |
|---|---|
| `fs/read_write.c` | 必须有 `ksu_handle_sys_read`；**禁止** `ksu_vfs_read_hook`、`ksu_init_rc_hook` |
| `fs/stat.c` | 必须有 `ksu_handle_stat`、`ksu_handle_vfs_fstat`；禁止 `ksu_init_rc_hook` |
| `fs/exec.c` | 必须有 `ksu_handle_execveat`；禁止 `ksu_execveat_hook` |
| `fs/open.c` | 必须有 `ksu_handle_faccessat` |
| `kernel/reboot.c` | 必须有 `ksu_handle_sys_reboot` |
| `kernel/sys.c` | 必须有 `ksu_handle_setresuid` |
| `drivers/input/input.c` | 必须有 `ksu_handle_input_handle_event`；禁止 `ksu_input_hook` |
| `security/selinux/hooks.c` | 禁止 `is_ksu_transition` |

`scripts/patch_bakasu_hooks.py` 按 BakaSU 的 SUSFS 分支实际签名改造（已核对 main 源码）：

- `read` syscall：`static_branch_unlikely(&ksu_is_init_rc_hook_enabled)` → `ksu_handle_sys_read(fd, &buf, &count)`
- `vfs_statx_fd`：同一 static_key → `ksu_handle_vfs_fstat(fd, &stat->size)`
- `__do_execve_file` 入口：`susfs_is_current_proc_no_su()` 早退 + `ksu_su_compat_enabled` 判断，
  依 `susfs_is_sdcard_android_data_not_decrypted` 选 `ksu_handle_execveat` 或 `..._sucompat`
- `out_unmark`：`is_su_session` 时补 `ksu_handle_post_execveat_sucompat`
- `input_event`：同一 static_key → `ksu_handle_input_handle_event`
- `fs/exec.c` 额外补 `#include <linux/susfs_def.h>`（`susfs_is_current_proc_no_su` 是其中 static inline）

## 为什么还要 susfs_compat.py

BakaSU main 的 `kernel/supercall/dispatch.c` 与 `kernel/manager/throne_tracker.c` 引用了
`susfs_set_sus_path_uid_filter` / `susfs_parse_sus_path_app_strings`，
这两个是 **2.4.0 才加的**，2.3.0 的 4.19 分支没有。不补就是 undefined reference。
`scripts/susfs_compat.py` 在 `fs/susfs.c` 追加 no-op 桩并在头文件补声明。

## 关于 KPM / CONFIG_KPM

BakaSU **没有** `config KPM`（全树 0 命中，只有 userspace 的 deprecated supercall 注释）。
所以：

- defconfig 里照样写 `-e KPM`（有则启用，无则被 olddefconfig 丢弃，无害）；
- 真正的 KPM 能力由 `patch_linux` 在编译出的 Image 上注入，产出 `oImage` 覆盖回 `Image`；
- workflow 里 `enable_kpm` 开关控制这一步。

刷入后 KPM 模块放 `/data/adb/kp-next/kpm/*.kpm`，`kpatch kpm load <file>` 加载。

## 触发

Actions → **Build munch Kernel (BakaSU + SUSFS 2.3.0 + KPM)** → Run workflow

可调参数：`kernel_localversion`（默认 `-NKR-Munch+`）、`enable_kpm`（默认 true）。

产物 `Kernel-POCO-F4-munch-BakaSU-SUSFS230-KPM.zip`（AnyKernel3），仅 HyperOS/MIUI
（已内置面板 DTS 适配；AOSP 版刷这个会黑屏）。

## 本地复现

```bash
git clone --depth=1 -b android15-lineage22-mod \
  https://github.com/NKRLabs/kernel_xiaomi_sm8250_mod kernel_source
cd kernel_source

bash ../scripts/revert_susfs.sh .
git clone --depth=1 https://github.com/Baka-SU/BakaSU KernelSU
ln -sfn ../KernelSU/kernel drivers/kernelsu
printf '\nobj-$(CONFIG_KSU) += kernelsu/\n' >> drivers/Makefile
sed -i 's|^endmenu$|source "drivers/kernelsu/Kconfig"\n\nendmenu|' drivers/Kconfig

curl -fsSL https://raw.githubusercontent.com/JackA1ltman/NonGKI_Kernel_Build_2nd/732feefc0d4132bc313d39d7a511b9b7bbe51ddb/Patches/Patch/susfs_patch_to_4.19.patch | patch -p1 -N --forward --fuzz=3

python3 ../scripts/patch_bakasu_hooks.py .
python3 ../scripts/susfs_compat.py .
```

## 已知限制

- KPM 依赖 `patch_linux` 与目标 Image 的匹配；若上游 patch_linux 更新导致失败，
  去掉 `enable_kpm` 仍能出可用的 BakaSU + SUSFS 内核。
- SUSFS 版本锁在 2.3.0 的 4.19 修复分支某一 commit；升级需同步检查
  `susfs_compat.py` 是否仍有必要（2.4.0 自带那两个符号）。
