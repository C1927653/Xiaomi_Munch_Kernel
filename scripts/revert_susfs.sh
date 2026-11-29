#!/usr/bin/env bash
#
# 把 NKR 树里 SUSFS 1.5.7 污染过的文件回滚到「引入 SUSFS 之前」的干净状态。
#
# 背景：NKRLabs/kernel_xiaomi_sm8250_mod 的 SUSFS 是 1.5.7(commit 8509386c37)，
# 是在 78717342f1 里一次性塞进去的，改了 20+ 个核心文件。直接叠 2.4.0 的
# 4.19 补丁必然大面积 reject。
#
# 78717342f1 的父提交是 2b79d7cc，那才是干净态。用 raw 取回这些文件覆盖，
# 再把 1.5.7 独有的 susfs 实现文件删掉，由 2.4.0 补丁重新生成。
#
# 用法: revert_susfs.sh <kernel_source_dir>
set -euo pipefail

KSRC=${1:-kernel_source}
CLEAN_SHA=2b79d7cc37945a825c30d6427e5b92a1610b5cdb
BASE=https://raw.githubusercontent.com/NKRLabs/kernel_xiaomi_sm8250_mod/$CLEAN_SHA

cd "$KSRC"

# 78717342f1 改过的全部文件（.gitmodules / KernelSU-Next / drivers/kernelsu 软链除外）
# 仅回滚被 SUSFS 1.5.7 污染的文件。
# 注意：fs/exec.c、fs/open.c、fs/read_write.c、drivers/input/input.c、
# kernel/reboot.c  **不在**这里——1.5.7 没改它们，它们现在是 NKR 2026 形态，
# 保留上游修复，由 patch_bakasu_hooks.py 就地改造。
FILES="
block/ioprio.c
fs/Makefile
fs/dcache.c
fs/namei.c
fs/namespace.c
fs/notify/fdinfo.c
fs/overlayfs/inode.c
fs/overlayfs/readdir.c
fs/overlayfs/super.c
fs/proc/base.c
fs/proc/cmdline.c
fs/proc/fd.c
fs/proc/task_mmu.c
fs/proc_namespace.c
fs/readdir.c
fs/stat.c
fs/statfs.c
fs/super.c
include/linux/mount.h
include/linux/sched.h
kernel/kallsyms.c
kernel/sys.c
mm/memory.c
security/selinux/avc.c
"

for f in $FILES; do
  mkdir -p "$(dirname "$f")"
  curl -fsSL --retry 3 --max-time 60 "$BASE/$f" -o "$f"
  printf '  revert %-26s %5s lines\n' "$f" "$(wc -l < "$f")"
done

# fs/exec.c / fs/stat.c 等 hook 文件现在的形状：2b79d7cc 版本把 ksu hook 放在
# do_execveat_common / vfs_statx 上，正好是 patch_bakasu_hooks.py 期望的锚点。
# 若这些文件没回滚，hook 会留在 do_execve 里，脚本锚点全部不命中。

# 1.5.7 独有实现文件必须删干净，否则与 2.4.0 重复定义
rm -f fs/susfs.c fs/sus_su.c \
      include/linux/susfs.h include/linux/susfs_def.h include/linux/sus_su.h

# 78717342f1 留下的编辑器残渣。
# !! 绝不能删 fs/dcache.c —— 它是真实内核源码，删了会 No rule to make target 'fs/dcache.o'。
# 也不要残留 fs/*.orig，因为 Makefile 只认 fs/dcache.c，.orig 留着只是脏。
rm -f fs/dcache.c.orig fs/namei.c.orig fs/namespace.c.orig

echo "[*] 残留 susfs 引用检查（应输出为空或仅注释）:"
grep -rn 'susfs_task_state' include/linux/sched.h kernel/sys.c fs/stat.c 2>/dev/null || true
echo "[DONE] 干净基座就绪"
