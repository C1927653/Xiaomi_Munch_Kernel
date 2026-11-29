#!/usr/bin/env python3
"""
就地剥离 NKR 树里内联的 SUSFS 1.5.7 代码块。

为什么不整份回滚：
  fs/super.c、mm/memory.c、kernel/kallsyms.c、fs/stat.c 这些文件 HEAD 上叠了
  跟 SUSFS 无关的上游修复（CFI 符号清理、ASB 安全合并、KernelSU hooks）。
  整份退回 2b79d7cc 会把那些修复一起删掉 —— 开机必经路径，直接第一屏无限重启。

做法：
  树里所有 SUSFS 代码都被 #ifdef CONFIG_KSU_SUSFS / #ifndef CONFIG_KSU_SUSFS_HIDE_*
  这类宏包着。逐个扫描、按 ifdef 嵌套深度整块删除，其余代码原样保留。

用法: strip_susfs.py <kernel_dir> [file ...]
      不给 file 时按内置清单处理。
"""
import pathlib
import re
import sys

DEFAULT_FILES = [
    "fs/dcache.c",
    "fs/namei.c",
    "fs/namespace.c",
    "fs/notify/fdinfo.c",
    "fs/overlayfs/inode.c",
    "fs/overlayfs/readdir.c",
    "fs/overlayfs/super.c",
    "fs/proc/cmdline.c",
    "fs/proc/fd.c",
    "fs/proc/task_mmu.c",
    "fs/proc_namespace.c",
    "fs/readdir.c",
    "fs/stat.c",
    "fs/statfs.c",
    "include/linux/mount.h",
    "include/linux/sched.h",
    "kernel/kallsyms.c",
    "kernel/sys.c",
]

# 只匹配 SUSFS 自己的宏，不误伤 CONFIG_KSU
SUSFS_COND = re.compile(
    r"^\s*#\s*(ifdef|ifndef|if)\b.*\bCONFIG_KSU_SUSFS[A-Z0-9_]*\b"
)
IF_ANY = re.compile(r"^\s*#\s*(ifdef|ifndef|if)\b")
ELSE_ANY = re.compile(r"^\s*#\s*else\b")
ENDIF_ANY = re.compile(r"^\s*#\s*endif\b")


def strip(path: pathlib.Path) -> int:
    """删除 SUSFS 条件块，返回删掉的行数。"""
    lines = path.read_text(encoding="utf-8", errors="surrogateescape").splitlines(True)
    out, i, removed = [], 0, 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if SUSFS_COND.match(line):
            # 找到这个 if 块对应的 endif（考虑嵌套、else）
            depth = 0
            j = i
            while j < n:
                lj = lines[j]
                if IF_ANY.match(lj):
                    depth += 1
                elif ENDIF_ANY.match(lj):
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            if j >= n:
                # 不配对，保守放弃这个块
                out.append(line)
                i += 1
                continue
            removed += j - i + 1
            i = j + 1
            continue
        out.append(line)
        i += 1

    if removed:
        path.write_text("".join(out), encoding="utf-8", errors="surrogateescape")
    return removed


def strip_makefile(path: pathlib.Path) -> int:
    """fs/Makefile 里的 obj-$(CONFIG_KSU_SUSFS) += susfs.o 之类"""
    t = path.read_text(encoding="utf-8", errors="surrogateescape")
    lines = t.splitlines(True)
    keep = [l for l in lines if "CONFIG_KSU_SUSFS" not in l]
    removed = len(lines) - len(keep)
    if removed:
        path.write_text("".join(keep), encoding="utf-8", errors="surrogateescape")
    return removed


def main():
    if len(sys.argv) < 2:
        raise SystemExit("usage: strip_susfs.py <kernel_dir> [file ...]")
    root = pathlib.Path(sys.argv[1]).resolve()
    files = sys.argv[2:] or DEFAULT_FILES

    total = 0
    for rel in files:
        p = root / rel
        if not p.is_file():
            print(f"  SKIP {rel} (不存在)")
            continue
        if p.name == "Makefile" or p.name == "Kconfig":
            n = strip_makefile(p)
        else:
            n = strip(p)
        total += n
        print(f"  strip {rel:<28} -{n} lines")

    print(f"[DONE] 共剥离 {total} 行 SUSFS 1.5.7 代码")

    # 校验：不应再有 SUSFS 宏引用
    leak = []
    for rel in files:
        p = root / rel
        if not p.is_file():
            continue
        t = p.read_text(encoding="utf-8", errors="surrogateescape")
        if "CONFIG_KSU_SUSFS" in t:
            leak.append(rel)
    if leak:
        print("[!] 仍残留 CONFIG_KSU_SUSFS 引用：")
        for l in leak:
            print("   ", l)
        raise SystemExit(1)
    print("[OK] 无 SUSFS 宏残留")


if __name__ == "__main__":
    main()
