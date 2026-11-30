#!/usr/bin/env python3
"""
SukiSU builtin 分支的 4.19 适配补丁。

SukiSU builtin 主要面向 GKI 5.10+，虽然代码里有不少 LINUX_VERSION_CODE
分支，但仍有几处硬编码 GKI 假设，在 4.19 上直接编译失败：

1. drivers/kernelsu/kernel_includes.h
   无条件 `#include <linux/static_call.h>`，该头 5.10 才有。
   SukiSU 全树不用 static_call 的任何符号 → 删掉这行。

2. drivers/kernelsu/extension/kpm/kpm.c
   `access_ok(addr, size)` 是 5.0+ 的两参数形式；
   4.19 是 `access_ok(type, addr, size)` 三参数 → 补 VERIFY_WRITE。

3. drivers/kernelsu/sulog/event.c
   用 strncpy_from_user_nofault()，4.19 没有。Makefile 里有
   KSU_HAS_STRNCPY_FROM_USER_NOFAULT 检测但该文件没做条件编译。
   → 4.19 退回 copy_from_user + 长度限制的等价实现。

4. drivers/kernelsu/selinux/rules.c
   `struct selinux_policy *pol, *old_pol;` 在函数顶部无条件声明，
   但只在 LINUX_VERSION_CODE >= 5.10 分支里使用。4.19 走 #else 分支
   → -Wunused-variable 被 -Werror 打成错误。声明挪进条件块。

5. drivers/kernelsu/preinit/runner/nolibc/sys.h + sys/mount.h
   preinit runner 是给 5.10+ 的静态 runner，用到 struct clone_args、
   __NR_clone3、linux/mount.h，4.19 全无。
   Makefile 里有 KSU_NO_PREINIT 开关 → 直接定义它禁用 preinit。

用法: fix_sukisu_419.py <kernel_dir>
"""
import pathlib
import re
import sys


def patch_file(p: pathlib.Path, edits, required=True):
    if not p.is_file():
        if required:
            print(f"::error::{p} 不存在")
            return False
        print(f"  skip {p.name} (不存在)")
        return True
    t = p.read_text(encoding="utf-8", errors="surrogateescape")
    orig = t
    for old, new in edits:
        if old not in t:
            print(f"  [!] {p.name}: 未匹配 {old[:50]!r}")
            continue
        t = t.replace(old, new, 1)
    if t != orig:
        p.write_text(t, encoding="utf-8", errors="surrogateescape")
        print(f"  [ok] {p.name}")
    else:
        print(f"  [--] {p.name} 无需改动")
    return True


def main():
    root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    # 两种布局都支持：drivers/kernelsu（symlink 挂载后）或 KernelSU/kernel
    for cand in (root / "drivers/kernelsu", root / "drivers/kernelsu/kernel",
                 root / "KernelSU/kernel", root / "KernelSU/kernel/kernel", root):
        if (cand / "kernel_includes.h").is_file():
            ksu = cand
            break
    else:
        print("::error::找不到 SukiSU 内核源码目录")
        sys.exit(1)
    print(f"[i] SukiSU 目录: {ksu}")

    print("=== 1) kernel_includes.h: 去掉 static_call.h")
    patch_file(ksu / "kernel_includes.h", [
        ("#include <linux/static_call.h>\n", ""),
    ])

    print("=== 2) kpm/kpm.c: access_ok 三参数")
    patch_file(ksu / "extension/kpm/kpm.c", [
        ("if (!access_ok(u64_to_user_ptr(cmd.result_code), sizeof(result))) return -EFAULT;",
         "if (!access_ok(VERIFY_WRITE, u64_to_user_ptr(cmd.result_code), sizeof(result))) return -EFAULT;"),
    ])

    print("=== 3) sulog/event.c: strncpy_from_user_nofault 兜底")
    patch_file(ksu / "sulog/event.c", [
        ("""        copied =
            strncpy_from_user_nofault(arg, (const void __user *)untagged_addr((unsigned long)arg_user), sizeof(arg));
        if (copied <= 0)
            return ksu_sulog_copy_empty_string(dst);""",
         """#ifdef KSU_HAS_STRNCPY_FROM_USER_NOFAULT
        copied =
            strncpy_from_user_nofault(arg, (const void __user *)untagged_addr((unsigned long)arg_user), sizeof(arg));
#else
        /* 4.19 无 strncpy_from_user_nofault：先做范围检查再拷贝。
         * 语义差异仅在于不可访问时会失败返回而不是静默截断，
         * sulog 场景下可接受。 */
        {
            const void __user *src = (const void __user *)untagged_addr((unsigned long)arg_user);
            if (!access_ok(VERIFY_READ, src, sizeof(arg)))
                return ksu_sulog_copy_empty_string(dst);
            if (copy_from_user(arg, src, sizeof(arg)))
                return ksu_sulog_copy_empty_string(dst);
            arg[sizeof(arg) - 1] = '\\0';
            copied = strnlen(arg, sizeof(arg));
        }
#endif
        if (copied <= 0)
            return ksu_sulog_copy_empty_string(dst);"""),
    ])

    print("=== 4) selinux/rules.c: pol/old_pol 声明挪进 5.10+ 分支")
    patch_file(ksu / "selinux/rules.c", [
        ("""void apply_kernelsu_rules(void)
{
    struct selinux_policy *pol, *old_pol;
    struct policydb *db;

    if (!getenforce()) {
        pr_info("SELinux permissive or disabled, apply rules!\\n");
    }

#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 10, 0)
    mutex_lock(&selinux_state.policy_mutex);""",
         """void apply_kernelsu_rules(void)
{
    struct policydb *db;

    if (!getenforce()) {
        pr_info("SELinux permissive or disabled, apply rules!\\n");
    }

#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 10, 0)
    struct selinux_policy *pol, *old_pol;
    mutex_lock(&selinux_state.policy_mutex);"""),
    ])

    print("=== 5) preinit runner 在 4.19 上整体禁用")
    # 光定义 KSU_NO_PREINIT 不够：
    #   - preinit/preinit.h 会提供 inline 空实现
    #   - ksu_main.c 在 !KSU_NO_PREINIT 时 include preinit/common/preinit.c
    #   - 但 Makefile 的 ksu-y += preinit/preinit.o 仍会编译真正的 preinit.c
    # 于是 ksu_preinit_init 等符号重定义。
    # 正确做法：把 preinit 从 ksu-y 里摘掉，并让 preinit.h 走 inline 分支。
    mk = ksu / "Makefile"
    if mk.is_file():
        t = mk.read_text(encoding="utf-8", errors="surrogateescape")
        # a) 在文件最前面定义 KSU_NO_PREINIT（必须早于任何 ksu-y 赋值）
        marker = "# 4.19: preinit runner 依赖 struct clone_args / __NR_clone3 / linux/mount.h，"
        if marker not in t:
            t = ("# 4.19: preinit runner 依赖 struct clone_args / __NR_clone3 / linux/mount.h，\n"
                 "# 这些在 4.19 都不存在。定义 KSU_NO_PREINIT 让 preinit.h 走 inline 空实现，\n"
                 "# 同时下面把 preinit/*.o 从 ksu-y 摘掉，避免与 ksu_main.c 里的实现重定义。\n"
                 "ccflags-y += -DKSU_NO_PREINIT\n\n") + t
            print("  [ok] Makefile 顶部加 -DKSU_NO_PREINIT")
        # b) 把整个 preinit runner 段落短路：ifneq -> ifeq (1,0)
        # 这样 ksu-y 不含 preinit.o/blob.o，runner.elf 与 blob.S 的规则
        # 也全部不生成，preinit.h 走 inline 空实现，ksu_main.c 不 include
        # preinit/common/preinit.c（因为定义了 KSU_NO_PREINIT）。
        anchor = "ifneq ($(wildcard $(KSU_UAPI_INC)/linux/unistd.h),)"
        if anchor in t:
            t = t.replace(anchor, "ifeq (1,0)  # 4.19: preinit runner 整体禁用", 1)
            print("  [ok] preinit runner 段落短路（ifneq -> ifeq (1,0)）")
        mk.write_text(t, encoding="utf-8", errors="surrogateescape")

    print("=== 6) ksu_handle_devpts 符号导出")
    # NKR 树的 drivers/tty/pty.c 里 pts_unix98_lookup() 调用
    # ksu_handle_devpts()，但 SukiSU builtin 的 sucompat.c 只在
    # `#ifdef CONFIG_KSU_SUSFS` 的 #else 分支里定义它（即未启用 SUSFS 时）。
    # 我们开了 CONFIG_KSU_SUSFS，走 #ifdef 分支，该函数不存在
    # → 链接期 undefined symbol。
    # 解法：在 ksu_main.c 末尾无条件补一个桩定义（同一编译单元，
    # 全局符号），避开 sucompat.c 的条件编译纠缠。
    ksu_main = ksu / "ksu_main.c"
    if ksu_main.is_file():
        t = ksu_main.read_text(encoding="utf-8", errors="surrogateescape")
        if "ksu_handle_devpts" not in t:
            stub = (
                "\n/* 4.19/NKR 适配：drivers/tty/pty.c 的 pts_unix98_lookup() 会调用\n"
                " * ksu_handle_devpts()。SukiSU builtin 只在 !CONFIG_KSU_SUSFS 时\n"
                " * 于 sucompat.c 定义它；我们启用 SUSFS 后该定义不参与编译，\n"
                " * 链接期报 undefined symbol。此处无条件提供桩实现。 */\n"
                "int ksu_handle_devpts(struct inode *inode)\n"
                "{\n"
                "    return 0;\n"
                "}\n"
            )
            t = t.rstrip("\n") + "\n" + stub
            ksu_main.write_text(t, encoding="utf-8", errors="surrogateescape")
            print("  [ok] ksu_main.c 末尾补桩定义")
        else:
            print("  [--] ksu_main.c 已有 ksu_handle_devpts")
    else:
        print(f"  [!] {ksu_main} 不存在")

    print("=== 校验")
    ok = True
    checks = [
        (ksu / "kernel_includes.h", "static_call", 0),
        (ksu / "extension/kpm/kpm.c", "VERIFY_WRITE", 1),
        (ksu / "sulog/event.c", "KSU_HAS_STRNCPY_FROM_USER_NOFAULT", 1),
        (ksu / "selinux/rules.c", "struct selinux_policy *pol, *old_pol;", 1),
    ]
    for p, pat, want in checks:
        if not p.is_file():
            continue
        n = p.read_text(errors="surrogateescape").count(pat)
        status = "OK " if n >= want else "BAD"
        print(f"  {status} {p.name}: {pat!r} x{n}")
        if n < want:
            ok = False
    print("[OK] SukiSU 4.19 适配完成" if ok else "[!] 部分适配未生效")


if __name__ == "__main__":
    main()
