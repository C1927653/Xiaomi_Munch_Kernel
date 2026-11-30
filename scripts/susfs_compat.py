#!/usr/bin/env python3
"""
补齐 SUSFS 2.3.0(4.19) 与 BakaSU main 之间的 ABI 缺口。

实测编译错误两类：

[1] fs/stat.c 缺 susfs_def.h
    ../fs/stat.c:85:6: error: implicit declaration of function 'susfs_is_current_app_uid'
    ../fs/stat.c:91:26: error: use of undeclared identifier 'STATX_SUS_KSTAT'
    ../fs/stat.c:95:25: error: use of undeclared identifier 'STATX_SUS_KSTAT_FUSE'
    原因：2.3.0 补丁的 fs/stat.c hunk 只加了 SUS_KSTAT 的 extern 声明，
          但 vfs_getattr_nosec 里用了 susfs_def.h 里的 static inline
          susfs_is_current_app_uid() 和 STATX_SUS_KSTAT / _FUSE 宏，
          该 hunk 没补 #include <linux/susfs_def.h>。

[2] BakaSU dispatch.c 用了 2.4.0 才有的 CMD 宏
    ../drivers/kernelsu/supercall/dispatch.c:1121:10:
        error: use of undeclared identifier 'CMD_SUSFS_SET_SUS_PATH_UID_FILTER'
    BakaSU main 的 dispatch.c 无条件引用：
        CMD_SUSFS_SET_SUS_PATH_UID_FILTER -> susfs_set_sus_path_uid_filter()
    2.3.0 的 susfs_def.h 没有这个 CMD 宏，2.3.0 的 susfs.c 也没有对应实现。
    做法：在 susfs_def.h 补 CMD 宏（取值与 2.4.0 一致 0x55560），
          在 susfs.c 补 no-op 实现（2.3.0 无 sus_path uid 过滤表）。

用法: python3 susfs_compat.py <kernel_dir>
"""
import pathlib
import sys

# ---- [1] fs/stat.c 补 include -------------------------------------------
STAT_INCLUDE_ANCHOR = """#include <linux/uaccess.h>
#include <asm/unistd.h>
"""
STAT_INCLUDE_NEW = """#include <linux/uaccess.h>
#include <asm/unistd.h>
#if defined(CONFIG_KSU_SUSFS) && defined(CONFIG_KSU_SUSFS_SUS_KSTAT)
#include <linux/susfs_def.h>
#endif
"""

# ---- [2a] susfs_def.h 补 CMD 宏 -----------------------------------------
CMD_DECL = """
/* ===== BakaSU compat: 2.4.0 才有的 CMD，2.3.0 补上以匹配 BakaSU dispatch.c ===== */
#define CMD_SUSFS_SET_SUS_PATH_UID_FILTER 0x55554
"""

# ---- [2b] susfs.c 补 no-op 实现 -----------------------------------------
STUB = r"""
/* ===== BakaSU compat: SUSFS 2.3.0 lacks these (added in 2.4.0) =====
 * BakaSU main 的 supercall/dispatch.c 与 manager/throne_tracker.c 无条件引用它们。
 * 2.3.0 的 SUS_PATH 没有 per-uid 过滤表，这里按 no-op 处理，
 * 语义等同「不过滤」，与 2.3.0 原始行为一致。
 */
void susfs_set_sus_path_uid_filter(void __user **user_info)
{
	SUSFS_LOGI("susfs_set_sus_path_uid_filter: stub (2.3.0 has no sus_path uid filter)\n");
}

void susfs_parse_sus_path_app_strings(void)
{
	/* no-op: 2.3.0 无 sus_path uid bitmap */
}
"""

DECL = """
/* BakaSU compat stubs (SUSFS 2.3.0 缺失) */
void susfs_set_sus_path_uid_filter(void __user **user_info);
void susfs_parse_sus_path_app_strings(void);
"""


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: susfs_compat.py <kernel_dir>")
    root = pathlib.Path(sys.argv[1]).resolve()

    # ---------------------------------------------------------------- [1]
    p = root / "fs/stat.c"
    t = p.read_text(encoding="utf-8", errors="surrogateescape")
    if "#include <linux/susfs_def.h>" in t:
        print("[=] fs/stat.c 已含 susfs_def.h")
    else:
        if STAT_INCLUDE_ANCHOR not in t:
            raise SystemExit("[FAIL] fs/stat.c 找不到 include 锚点")
        t = t.replace(STAT_INCLUDE_ANCHOR, STAT_INCLUDE_NEW, 1)
        p.write_text(t, encoding="utf-8", errors="surrogateescape")
        print("[+] fs/stat.c 补 #include <linux/susfs_def.h>（SUS_KSTAT 需要）")

    # ---------------------------------------------------------------- [2a]
    p = root / "include/linux/susfs_def.h"
    t = p.read_text(encoding="utf-8", errors="surrogateescape")
    if "CMD_SUSFS_SET_SUS_PATH_UID_FILTER" in t:
        print("[=] susfs_def.h 已含 CMD_SUSFS_SET_SUS_PATH_UID_FILTER")
    else:
        t = t + CMD_DECL
        p.write_text(t, encoding="utf-8", errors="surrogateescape")
        print("[+] include/linux/susfs_def.h 补 CMD_SUSFS_SET_SUS_PATH_UID_FILTER")

    # ---------------------------------------------------------------- [2b]
    p = root / "fs/susfs.c"
    t = p.read_text(encoding="utf-8", errors="surrogateescape")
    if "susfs_set_sus_path_uid_filter" in t:
        print("[=] fs/susfs.c 已含 compat 实现")
    else:
        t = t + STUB
        p.write_text(t, encoding="utf-8", errors="surrogateescape")
        print("[+] fs/susfs.c 补 susfs_set_sus_path_uid_filter / susfs_parse_sus_path_app_strings")

    # ---------------------------------------------------------------- [2c]
    p = root / "include/linux/susfs.h"
    t = p.read_text(encoding="utf-8", errors="surrogateescape")
    if "susfs_set_sus_path_uid_filter" in t:
        print("[=] include/linux/susfs.h 已含声明")
    else:
        anchor = "void susfs_init(void);"
        if anchor in t:
            t = t.replace(anchor, anchor + "\n" + DECL, 1)
        else:
            t = t + DECL
        p.write_text(t, encoding="utf-8", errors="surrogateescape")
        print("[+] include/linux/susfs.h 补声明")

    print("[DONE] susfs compat")


if __name__ == "__main__":
    main()
