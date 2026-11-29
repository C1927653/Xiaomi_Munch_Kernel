#!/usr/bin/env python3
"""
NKR(4.19.325) 树适配 BakaSU **SUSFS inline hook** 路线。

为什么是这条路线：
  BakaSU 的 kernel/Kconfig 里，KSU_SUSFS 位于 `choice prompt "KernelSU Hooking Method"`
  内部（第 104 行，endchoice 在 113 行），是三种 hook 方式的第三项：
      KSU_TRACEPOINT_HOOK / KSU_MANUAL_HOOK / KSU_SUSFS
  所以 `-e KSU_MANUAL_HOOK -e KSU_SUSFS` 会因 choice 冲突被后者覆盖
  （olddefconfig 会打印 "KSU_SUSFS changes choice state" 并丢掉 MANUAL）。
  一旦选了 KSU_SUSFS，BakaSU 就 include kernel/tools/inline_hook_check.mk，
  它检查的是下面这套符号，并且**明确把 ksu_init_rc_hook 判为不兼容**。

inline_hook_check.mk 硬检查（缺一个 $(error)）：
    fs/read_write.c    ksu_handle_sys_read
    fs/stat.c          ksu_handle_stat, ksu_handle_vfs_fstat
    fs/exec.c          ksu_handle_execveat
    fs/open.c          ksu_handle_faccessat
    kernel/reboot.c    ksu_handle_sys_reboot
    kernel/sys.c       ksu_handle_setresuid
    drivers/input/input.c ksu_handle_input_handle_event
禁止出现（出现即 $(error)）：
    fs/read_write.c    ksu_vfs_read_hook
    fs/read_write.c    ksu_init_rc_hook
    fs/stat.c          ksu_init_rc_hook
    drivers/input/input.c ksu_input_hook
    fs/exec.c          ksu_execveat_hook
    security/selinux/hooks.c is_ksu_transition

BakaSU 在 KSU_SUSFS 分支下的实际定义（已核对 main 分支源码）：
    ksu_handle_sys_read(unsigned int fd, char __user **buf_ptr, size_t *count_ptr)
        —— ksud_integration.c:764，需要开关 ksu_is_init_rc_hook_enabled（static_key）
    ksu_handle_vfs_fstat(int fd, loff_t *kstat_size_ptr)
        —— ksud_integration.c:677
    ksu_handle_setresuid(uid_t ruid, uid_t euid, uid_t suid)
        —— setuid_hook.c:182
    ksu_handle_execveat / ksu_handle_execveat_sucompat / ksu_handle_post_execveat_sucompat
        —— sucompat.c（CONFIG_KSU_SUSFS 分支）
    extern struct static_key_true ksu_su_compat_enabled;（KSU_COMPAT_USE_STATIC_KEY 下是 static_key_true）
    extern struct static_key_true susfs_is_sdcard_android_data_not_decrypted;（2.3.0 补丁提供）
    extern bool __ksu_is_allow_uid_for_current(uid_t uid);

defconfig 必须：
    -e KSU -e KSU_SUSFS ...（不要 KSU_MANUAL_HOOK / KSU_TRACEPOINT_HOOK）

用法: python3 patch_bakasu_hooks.py <kernel_dir>
"""
import pathlib
import re
import sys

CHANGED = []
SKIPPED = []


def read(p):
    return pathlib.Path(p).read_text(encoding="utf-8", errors="surrogateescape")


def write(p, s):
    pathlib.Path(p).write_text(s, encoding="utf-8", errors="surrogateescape")


def sub1(pat, new, text, tag, flags=0):
    n = len(re.findall(pat, text, flags))
    if n == 0:
        SKIPPED.append(tag)
        return text, False
    if n > 1:
        raise SystemExit(f"[FAIL:{tag}] 正则命中 {n} 次（要求 1）")
    return re.sub(pat, new, text, count=1, flags=flags), True


# ================================================================ fs/exec.c
def patch_exec(root):
    """__do_execve_file 入口挂 execveat，out_unmark 挂 post_execveat。"""
    p = root / "fs/exec.c"
    t = read(p)
    orig = t

    # 1) 旧声明块整段删除（ksu_execveat_hook 不兼容；正确声明已插在
    #    __do_execve_file 之前，见第 5 步）
    t, _ = sub1(
        r"#ifdef CONFIG_KSU\s*\nextern bool ksu_execveat_hook[^\n]*\n"
        r"(?:extern int ksu_handle_execveat[^;]*;\n)"
        r"(?:extern int ksu_handle_execveat_sucompat[^;]*;\n)?"
        r"#endif\n", "", t, "exec.decl")

    # 2) do_execve() 里的旧分支：整段删（hook 已挪进 __do_execve_file）
    t, _ = sub1(
        r"[ \t]*#ifdef CONFIG_KSU[ \t]*\n"
        r"[ \t]*if \(unlikely\(ksu_execveat_hook\)\)\n"
        r"[ \t]*ksu_handle_execveat\([^;]*;\n"
        r"[ \t]*else\n"
        r"[ \t]*ksu_handle_execveat_sucompat\([^;]*;\n"
        r"[ \t]*#endif\n", "", t, "exec.do_execve_call")

    # 3) compat_do_execve() 里的旧调用
    t, _ = sub1(
        r"[ \t]*#ifdef CONFIG_KSU[ \t]*\n"
        r"[ \t]*if \(!ksu_execveat_hook\)\n"
        r"[ \t]*ksu_handle_execveat_sucompat\([^;]*;[^\n]*\n"
        r"[ \t]*#endif\n", "", t, "exec.compat_call")

    # 5a) susfs_def.h：susfs_is_current_proc_no_su 是其中 static inline，
    #     必须放在文件顶部 include 区，不能塞在函数之前的位置。
    if "#include <linux/susfs_def.h>" not in t:
        inc_anchor = "#include <linux/sched/task.h>"
        if inc_anchor in t:
            t = t.replace(inc_anchor,
                          "#ifdef CONFIG_KSU_SUSFS\n#include <linux/susfs_def.h>\n#endif\n"
                          + inc_anchor, 1)
        else:
            raise SystemExit("[FAIL] fs/exec.c 找不到 include 锚点")

    # 5b) extern 声明必须早于 __do_execve_file（hook 使用点在函数体内）。
    if "#endif /* _LINUX_EXEC_KSU_DECL */" not in t:
        anchor = "static int __do_execve_file(int fd, struct filename *filename,"
        decl = """#ifdef CONFIG_KSU_SUSFS
extern struct static_key_true ksu_su_compat_enabled;
extern struct static_key_true susfs_is_sdcard_android_data_not_decrypted;
extern bool __ksu_is_allow_uid_for_current(uid_t uid);
extern int ksu_handle_execveat(int *fd, struct filename **filename_ptr, void *argv,
			void *envp, int *flags);
extern int ksu_handle_execveat_sucompat(int *fd, struct filename **filename_ptr, void *argv,
				void *envp, int *flags);
extern int ksu_handle_post_execveat_sucompat(int *fd, struct filename **filename_ptr, void *argv,
				void *envp, int *flags, int *retval);
#endif /* _LINUX_EXEC_KSU_DECL */

"""
        if anchor not in t:
            raise SystemExit("[FAIL] 找不到 __do_execve_file 定义")
        t = t.replace(anchor, decl + anchor, 1)

    # 6) __do_execve_file 入口挂 pre hook
    if "is_su_session" not in t:
        old_head = """static int __do_execve_file(int fd, struct filename *filename,
\t\t\t    struct user_arg_ptr argv,
\t\t\t    struct user_arg_ptr envp,
\t\t\t    int flags, struct file *file)
{
\tchar *pathbuf = NULL;
\tstruct linux_binprm *bprm;
\tstruct files_struct *displaced;
\tint retval;

\tif (IS_ERR(filename))
\t\treturn PTR_ERR(filename);
"""
        new_head = """static int __do_execve_file(int fd, struct filename *filename,
\t\t\t    struct user_arg_ptr argv,
\t\t\t    struct user_arg_ptr envp,
\t\t\t    int flags, struct file *file)
{
\tchar *pathbuf = NULL;
\tstruct linux_binprm *bprm;
\tstruct files_struct *displaced;
\tint retval;

#ifdef CONFIG_KSU_SUSFS
\tbool is_su_session = false;
#endif

\tif (IS_ERR(filename))
\t\treturn PTR_ERR(filename);

#ifdef CONFIG_KSU_SUSFS
\tif (likely(susfs_is_current_proc_no_su()))
\t\tgoto orig_flow;
\tif (static_branch_unlikely(&ksu_su_compat_enabled)) {
\t\tif (static_branch_unlikely(&susfs_is_sdcard_android_data_not_decrypted))
\t\t\tis_su_session = !ksu_handle_execveat(&fd, &filename, &argv, &envp, &flags);
\t\telse
\t\t\tis_su_session = !ksu_handle_execveat_sucompat(&fd, &filename, &argv, &envp, &flags);
\t}
orig_flow:
#endif
"""
        t = t.replace(old_head, new_head, 1)
        if "is_su_session" not in t:
            raise SystemExit("[FAIL:exec.head] __do_execve_file 头部锚点未命中")

        # 5) out_unmark 之后挂 post hook
        old_unmark = """out_unmark:
\tcurrent->fs->in_exec = 0;
\tcurrent->in_execve = 0;

out_free:
"""
        new_unmark = """out_unmark:
\tcurrent->fs->in_exec = 0;
\tcurrent->in_execve = 0;

#ifdef CONFIG_KSU_SUSFS
\tif (unlikely(is_su_session))
\t\t(void)ksu_handle_post_execveat_sucompat(&fd, &filename, &argv, &envp, &flags, &retval);
#endif

out_free:
"""
        t = t.replace(old_unmark, new_unmark, 1)
        if "ksu_handle_post_execveat_sucompat(&fd" not in t:
            raise SystemExit("[FAIL:exec.unmark] out_unmark 锚点未命中")
    else:
        SKIPPED.append("exec.body")

    if t != orig:
        write(p, t)
        CHANGED.append("fs/exec.c")


# ========================================================== fs/read_write.c
def patch_read_write(root):
    """替换 read syscall 的 hook 为 BakaSU inline 形态（static_key + 2 参调用）。"""
    p = root / "fs/read_write.c"
    t = read(p)
    orig = t

    # 1) 删掉 vfs_read 上的旧 hook（ksu_vfs_read_hook 属不兼容）
    t, _ = sub1(
        r"#ifdef CONFIG_KSU[ \t]*\nextern bool ksu_vfs_read_hook[^\n]*\n"
        r"(?:extern int ksu_handle_vfs_read[^;]*;\n)?"
        r"#endif[ \t]*\n", "", t, "rw.vfs_decl")
    t, _ = sub1(
        r"[ \t]*#ifdef CONFIG_KSU[ \t]*\n"
        r"[ \t]*if \(unlikely\(ksu_vfs_read_hook\)\)\n"
        r"[ \t]*ksu_handle_vfs_read\([^;]*;\n"
        r"[ \t]*#endif[ \t]*\n", "", t, "rw.vfs_call")

    # 2) read syscall 上重写为 inline 形态
    old_read = """#ifdef CONFIG_KSU
extern bool ksu_vfs_read_hook __read_mostly;
extern int ksu_handle_sys_read(unsigned int fd, char __user **buf_ptr,
\t\t\tsize_t *count_ptr);
#endif

SYSCALL_DEFINE3(read, unsigned int, fd, char __user *, buf, size_t, count)
{
#ifdef CONFIG_KSU
\tif (unlikely(ksu_vfs_read_hook))
\t\tksu_handle_sys_read(fd, &buf, &count);
#endif
\treturn ksys_read(fd, buf, count);
}
"""
    new_read = """#ifdef CONFIG_KSU_SUSFS
extern struct static_key_true ksu_is_init_rc_hook_enabled;
extern int ksu_handle_sys_read(unsigned int fd, char __user **buf_ptr,
\t\t\tsize_t *count_ptr);
#endif

SYSCALL_DEFINE3(read, unsigned int, fd, char __user *, buf, size_t, count)
{
#ifdef CONFIG_KSU_SUSFS
\tif (static_branch_unlikely(&ksu_is_init_rc_hook_enabled))
\t\tksu_handle_sys_read(fd, &buf, &count);
#endif
\treturn ksys_read(fd, buf, count);
}
"""
    if old_read in t:
        t = t.replace(old_read, new_read, 1)
    else:
        # 已经是 NKR 形态（只有 ksu_handle_sys_read，无 vfs hook）
        t = t.replace(
            "/* 占位 */", "/* 占位 */")  # no-op
        t, _ = sub1(
            r"#ifdef CONFIG_KSU\s*\nextern bool ksu_vfs_read_hook[^\n]*\n"
            r"extern int ksu_handle_sys_read[^;]*;\n#endif",
            """#ifdef CONFIG_KSU_SUSFS
extern struct static_key_true ksu_is_init_rc_hook_enabled;
extern int ksu_handle_sys_read(unsigned int fd, char __user **buf_ptr,
\t\t\tsize_t *count_ptr);
#endif""", t, "rw.decl2")
        t, _ = sub1(
            r"#ifdef CONFIG_KSU\s*\n\tif \(unlikely\(ksu_vfs_read_hook\)\)\n"
            r"\t\tksu_handle_sys_read\(fd, &buf, &count\);\n#endif",
            """#ifdef CONFIG_KSU_SUSFS
\tif (static_branch_unlikely(&ksu_is_init_rc_hook_enabled))
\t\tksu_handle_sys_read(fd, &buf, &count);
#endif""", t, "rw.call2")

    if "ksu_init_rc_hook" in t:
        raise SystemExit("[FAIL] ksu_init_rc_hook 残留（inline_hook_check 会 $(error)）")

    if t != orig:
        write(p, t)
        CHANGED.append("fs/read_write.c")


# ================================================================ fs/stat.c
def patch_stat(root):
    """vfs_statx_fd 挂 ksu_handle_vfs_fstat；vfs_statx 挂 ksu_handle_stat。"""
    p = root / "fs/stat.c"
    t = read(p)
    orig = t

    # 声明区统一换成 CONFIG_KSU_SUSFS 版本（幂等）
    if "ksu_handle_vfs_fstat" not in t:
        t, _ = sub1(
            r"#ifdef CONFIG_KSU\s*\nextern int ksu_handle_stat[^;]*;\n#endif",
            """#ifdef CONFIG_KSU_SUSFS
extern struct static_key_true ksu_is_init_rc_hook_enabled;
extern void ksu_handle_vfs_fstat(int fd, loff_t *kstat_size_ptr);
#endif
#ifdef CONFIG_KSU
extern int ksu_handle_stat(int *dfd, const char __user **filename_user, int *flags);
#endif""", t, "stat.decl")
    else:
        SKIPPED.append("stat.decl")

    # vfs_statx_fd：补 ksu_handle_vfs_fstat
    if "ksu_handle_vfs_fstat" not in t:
        old_fd = """\t\tvfs_getattr(&f.file->f_path, stat,
\t\t\t\t    request_mask, query_flags);
\t\tfdput(f);
"""
        new_fd = """\t\tvfs_getattr(&f.file->f_path, stat,
\t\t\t\t    request_mask, query_flags);
#ifdef CONFIG_KSU_SUSFS
\t\tif (static_branch_unlikely(&ksu_is_init_rc_hook_enabled))
\t\t\tksu_handle_vfs_fstat(fd, &stat->size);
#endif
\t\tfdput(f);
"""
        if old_fd not in t:
            raise SystemExit("[FAIL:stat.vfs_statx_fd] 锚点未命中")
        t = t.replace(old_fd, new_fd, 1)
    else:
        SKIPPED.append("stat.vfs_fstat")

    if t != orig:
        write(p, t)
        CHANGED.append("fs/stat.c")


# ============================================================ kernel/reboot.c
def patch_reboot(root):
    p = root / "kernel/reboot.c"
    t = read(p)
    orig = t
    if "ksu_handle_sys_reboot" not in t:
        old = """\tstruct pid_namespace *pid_ns = task_active_pid_ns(current);
\tchar buffer[256];
\tint ret = 0;
"""
        new = """\tstruct pid_namespace *pid_ns = task_active_pid_ns(current);
\tchar buffer[256];
\tint ret = 0;

#ifdef CONFIG_KSU
\tksu_handle_sys_reboot(magic1, magic2, cmd, &arg);
#endif
"""
        if old not in t:
            raise SystemExit("[FAIL:reboot.body] 锚点未命中")
        t = t.replace(old, new, 1)
        t = t.replace("SYSCALL_DEFINE4(reboot, int, magic1",
                      "#ifdef CONFIG_KSU\n"
                      "extern int ksu_handle_sys_reboot(int magic1, int magic2, unsigned int cmd, void __user **arg);\n"
                      "#endif\n\n"
                      "SYSCALL_DEFINE4(reboot, int, magic1", 1)
    else:
        SKIPPED.append("reboot")
    if t != orig:
        write(p, t)
        CHANGED.append("kernel/reboot.c")


# ============================================================== kernel/sys.c
def patch_sys(root):
    """inline_hook_check 要求 kernel/sys.c 里有 ksu_handle_setresuid。"""
    p = root / "kernel/sys.c"
    t = read(p)
    orig = t
    if "ksu_handle_setresuid" not in t:
        old = """long __sys_setresuid(uid_t ruid, uid_t euid, uid_t suid)
{
\tstruct user_namespace *ns = current_user_ns();
\tconst struct cred *old;
\tstruct cred *new;
\tint retval;
\tkuid_t kruid, keuid, ksuid;
"""
        new = """#ifdef CONFIG_KSU
extern int ksu_handle_setresuid(uid_t ruid, uid_t euid, uid_t suid);
#endif

long __sys_setresuid(uid_t ruid, uid_t euid, uid_t suid)
{
\tstruct user_namespace *ns = current_user_ns();
\tconst struct cred *old;
\tstruct cred *new;
\tint retval;
\tkuid_t kruid, keuid, ksuid;

#ifdef CONFIG_KSU
\tksu_handle_setresuid(ruid, euid, suid);
#endif
"""
        if old not in t:
            raise SystemExit("[FAIL:sys.setresuid] 锚点未命中")
        t = t.replace(old, new, 1)
    else:
        SKIPPED.append("sys.setresuid")
    if t != orig:
        write(p, t)
        CHANGED.append("kernel/sys.c")


# =================================================== drivers/input/input.c
def patch_input(root):
    """改成 BakaSU inline 形态：static_key + 直调，不能留 ksu_input_hook。"""
    p = root / "drivers/input/input.c"
    t = read(p)
    orig = t

    old = """#ifdef CONFIG_KSU
extern bool ksu_input_hook __read_mostly;
extern int ksu_handle_input_handle_event(unsigned int *type, unsigned int *code, int *value);
#endif
"""
    new = """#ifdef CONFIG_KSU_SUSFS
extern struct static_key_true ksu_is_input_hook_enabled;
extern int ksu_handle_input_handle_event(unsigned int *type, unsigned int *code, int *value);
#endif
"""
    t, _ = sub1(re.escape(old), new, t, "input.decl")

    new_call = """#ifdef CONFIG_KSU_SUSFS
\tif (static_branch_unlikely(&ksu_is_input_hook_enabled))
\t\tksu_handle_input_handle_event(&type, &code, &value);
#endif
"""
    t, _ = sub1(
        r"[ \t]*#ifdef CONFIG_KSU[ \t]*\n"
        r"[ \t]*if \(unlikely\(ksu_input_hook\)\)\n"
        r"[ \t]*ksu_handle_input_handle_event\([^;]*;\n"
        r"[ \t]*#endif[ \t]*\n",
        new_call, t, "input.call")

    if "ksu_input_hook" in t:
        raise SystemExit("[FAIL] ksu_input_hook 残留")

    if t != orig:
        write(p, t)
        CHANGED.append("drivers/input/input.c")


# =================================================================== verify
def verify(root):
    need = {
        "fs/exec.c": ["ksu_handle_execveat"],
        "fs/open.c": ["ksu_handle_faccessat"],
        "fs/read_write.c": ["ksu_handle_sys_read"],
        "fs/stat.c": ["ksu_handle_stat", "ksu_handle_vfs_fstat"],
        "kernel/reboot.c": ["ksu_handle_sys_reboot"],
        "kernel/sys.c": ["ksu_handle_setresuid"],
        "drivers/input/input.c": ["ksu_handle_input_handle_event"],
    }
    bad = []
    for f, syms in need.items():
        txt = read(root / f)
        for s in syms:
            if s not in txt:
                bad.append(f"{f}: 缺 {s}")
    for f, sym in [("fs/read_write.c", "ksu_vfs_read_hook"),
                   ("fs/read_write.c", "ksu_init_rc_hook"),
                   ("fs/stat.c", "ksu_init_rc_hook"),
                   ("fs/exec.c", "ksu_execveat_hook"),
                   ("drivers/input/input.c", "ksu_input_hook"),
                   ("security/selinux/hooks.c", "is_ksu_transition")]:
        txt = read(root / f)
        if sym in txt:
            bad.append(f"{f}: 残留不兼容符号 {sym}")
    if bad:
        raise SystemExit("[FAIL] 校验未通过:\n  " + "\n  ".join(bad))
    print("[OK] inline_hook_check 符号齐全，不兼容符号已清除")


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: patch_bakasu_hooks.py <kernel_dir>")
    root = pathlib.Path(sys.argv[1]).resolve()
    patch_exec(root)
    patch_read_write(root)
    patch_stat(root)
    patch_reboot(root)
    patch_sys(root)
    patch_input(root)
    verify(root)
    print("[CHANGED]", ", ".join(CHANGED) or "(none)")
    print("[DONE]")


if __name__ == "__main__":
    main()
