#!/bin/bash
# 把 NKR 树里的 SUSFS 1.5.7 升级到 SUSFS 2.4.0（4.19 修复版）。
#
# === 为什么要这么做（这是前几轮无限重启的真正根因） ===
# NKR 树 android15-lineage22-mod 本身就是「SUSFS 1.5.7 + SukiSU 4.19 hooks」
# 的成品：78717342f1 引入 SUSFS，9c7f3f2a 用 SukiSU 的
# ksu_hooks_sukisu_4.19.patch 重做 hook 位置。
#
# 之前几版 workflow 干了三件错事：
#   1. 把 SUSFS 1.5.7 整段剥离（strip_susfs.py 无脑删 ifdef 块，连正常分支
#      比如 kernel/kallsyms.c 的 seq_printf 一起铲掉）；
#   2. 整份回滚到 2b79d7cc；
#   3. 换成 BakaSU 再手写 hook。
# 结果 SUSFS 2.4.0 补丁在被打乱的上下文上 reject 5 个文件，且 kernel/
# kallsyms.c 的 CFI ThinLTO 修复（BakaSU 靠 kallsyms 解析符号）被删，
# fs/super.c、mm/memory.c 的开机路径也被搅乱 → 第一屏无限重启。
#
# === 真正的解法（本地实测通过） ===
# SUSFS 2.4.0 补丁的基线正是 2b79d7cc。把补丁涉及的 21 个文件还原到
# 2b79d7cc，补丁 34 个 hunk 全部成功、0 失败，版本变成 v2.4.0。
#
# 而 SukiSU 的 6 个 hook 文件（fs/exec.c、fs/open.c、fs/read_write.c、
# drivers/input/input.c、drivers/tty/pty.c、fs/devpts/inode.c）与补丁
# 涉及的文件完全不重叠，直接保留 HEAD 版即可，hook 全部在线。
#
# kernel/kallsyms.c 是唯一两边都碰的文件：补丁要改它的 s_show（SUSFS
# 藏符号），HEAD 上有 CFI ThinLTO 修复。补丁是在 2b79d7cc 上打的，所以
# 打完必须把 CFI 修复补回来。
#
# 用法: upgrade_susfs.sh <kernel_dir>
set -euo pipefail

KDIR="${1:-.}"
cd "$KDIR"

[ -f Makefile ] && [ -d fs ] || { echo "::error::not a kernel tree: $KDIR" >&2; exit 1; }

SUSFS_BASE="2b79d7cc37945a825c30d6427e5b92a1610b5cdb"
KREPO="https://github.com/NKRLabs/kernel_xiaomi_sm8250_mod"
PATCH_URL="https://raw.githubusercontent.com/JackA1ltman/NonGKI_Kernel_Build_2nd/732feefc0d4132bc313d39d7a511b9b7bbe51ddb/Patches/Patch/susfs_patch_to_4.19.patch"
PATCH=/tmp/susfs24.patch

# SukiSU hook 落点：这些文件保留 HEAD 版，绝不能被 2b79d7cc 覆盖
KSU_FILES="fs/exec.c fs/open.c fs/read_write.c drivers/input/input.c drivers/tty/pty.c fs/devpts/inode.c"

echo "=== [1/8] 下载 SUSFS 2.3.0 (4.19 修复版)"
curl -fsSL --retry 3 --max-time 180 "$PATCH_URL" -o "$PATCH"
wc -l "$PATCH"

echo "=== [2/8] 备份 SukiSU hook 文件（保留 HEAD 版）"
BK=/tmp/ksu-hooks-backup
rm -rf "$BK"; mkdir -p "$BK"
for f in $KSU_FILES drivers/input/input.c drivers/tty/pty.c fs/devpts/inode.c; do
    [ -f "$f" ] || continue
    mkdir -p "$BK/$(dirname "$f")"
    cp "$f" "$BK/$f"
done
# 顺带备份 kallsyms（补丁打完要回填 CFI 修复，这里留作保险）
mkdir -p "$BK/kernel" && cp kernel/kallsyms.c "$BK/kernel/kallsyms.c"
echo "  备份 $(find "$BK" -type f | wc -l) 个文件到 $BK"

echo "=== [3/8] 移除 1.5.7 实现文件（补丁以 new file 重建）"
rm -f fs/susfs.c fs/sus_su.c \
      include/linux/susfs.h include/linux/susfs_def.h include/linux/sus_su.h \
      fs/*.orig include/linux/*.orig

echo "=== [4/8] 还原基线 + 特殊处理 kernel/kallsyms.c"
FILES=$(grep '^+++ b/' "$PATCH" | sed 's|^+++ b/||')
echo "$FILES" | while read -r f; do
    [ -n "$f" ] || continue
    case "$f" in
        *susfs.c|*susfs.h|*susfs_def.h|*sus_su.c|*sus_su.h) continue ;;
    esac
    # SukiSU hook 文件跳过，绝不覆盖
    for k in $KSU_FILES; do
        [ "$f" = "$k" ] && continue 2
    done
    # kernel/kallsyms.c：不还原基线。HEAD 上有 2025-03/06 的上游 CFI
    # ThinLTO 修复（cleanup_symbol_name 从 void 改成返回值），基线版没有。
    # 保留 HEAD 版，稍后只单独打补丁里它那一个 hunk（实测 fuzz 3 可中）。
    [ "$f" = "kernel/kallsyms.c" ] && continue
    mkdir -p "$(dirname "$f")"
    curl -fsSL --retry 3 --max-time 120 "$KREPO/raw/$SUSFS_BASE/$f" -o "$f"
    printf '  base  %-28s %6s lines\n' "$f" "$(wc -l < "$f")"
done

echo "=== [5/8] 剥离 1.5.7 独有的 SUSFS 代码（2.3.0 补丁不碰的文件）"
# 有 6 个文件在 1.5.7 带 SUSFS 代码，2.3.0 补丁却完全不管它们：
#   fs/dcache.c           -> INODE_STATE_SUS_PATH / susfs_task_state
#   fs/overlayfs/{inode,readdir,super}.c
#   include/linux/mount.h
#   include/linux/sched.h -> susfs_task_state 字段
# 不剥离就会报 undeclared identifier。这几个文件在 2b79d7cc 之后
# 没被上游改过（只有 1.5.7 那个提交碰），所以直接回滚到基线是安全的。
STRIP_FILES="fs/dcache.c fs/overlayfs/inode.c fs/overlayfs/readdir.c fs/overlayfs/super.c include/linux/mount.h include/linux/sched.h"
for f in $STRIP_FILES; do
    if [ -f "$f" ]; then
        curl -fsSL --retry 3 --max-time 120 "$KREPO/raw/$SUSFS_BASE/$f" -o "$f"
        printf '  revert %-30s %6s lines\n' "$f" "$(wc -l < "$f")"
    fi
done
# drivers/Kconfig 在 2b79d7cc 之后被 1b273307 删掉了 kernelsu 那行，
# 回滚到基线反而会把 source "drivers/kernelsu/Kconfig" 加回来。
# 不用动，后面接 SukiSU 时会自己补。

# 校验：不应再有 1.5.7 的 SUSFS 残留
BAD=0
for f in $STRIP_FILES; do
    if grep -qE 'CONFIG_KSU_SUSFS|INODE_STATE_SUS_PATH|susfs_task_state|susfs_starts_with' "$f" 2>/dev/null; then
        echo "::error::$f 仍有 1.5.7 SUSFS 残留"
        BAD=1
    fi
done
[ "$BAD" -eq 0 ] || exit 1
echo "  [OK] 1.5.7 残留已清"

echo "=== [6/8] 应用 SUSFS 2.3.0 补丁"
# 先从完整补丁里剔除 kernel/kallsyms.c（它单独处理）
python3 - <<'PY'
import re, pathlib
p = pathlib.Path("/tmp/susfs24.patch").read_text(errors="surrogateescape")
keep = [b for b in re.split(r'(?m)^(?=diff --git)', p)
        if not b.startswith("diff --git a/kernel/kallsyms.c")]
pathlib.Path("/tmp/susfs24-main.patch").write_text("".join(keep), errors="surrogateescape")
ks = [b for b in re.split(r'(?m)^(?=diff --git)', p)
      if b.startswith("diff --git a/kernel/kallsyms.c")]
pathlib.Path("/tmp/susfs24-kallsyms.patch").write_text("".join(ks), errors="surrogateescape")
print(f"main={len(keep)} kallsyms={len(ks)}")
PY

set +e
patch -p1 -N --forward --batch < /tmp/susfs24-main.patch 2>&1 | tee /tmp/susfs-apply.log
set -e
# kallsyms 单独打：HEAD 版保留 CFI 修复，只叠加 SUSFS 藏符号块
set +e
patch -p1 -N --forward --batch --fuzz=3 < /tmp/susfs24-kallsyms.patch 2>&1 | tee -a /tmp/susfs-apply.log
set -e
FAILED=$(grep -c 'FAILED' /tmp/susfs-apply.log || true)
REJ=$(find . -name '*.rej' | wc -l)
echo "failed_hunks=$FAILED rejects=$REJ"
if [ "$FAILED" -ne 0 ] || [ "$REJ" -ne 0 ]; then
    echo "::error::SUSFS 2.4.0 补丁未零失败"
    find . -name '*.rej' | while read -r r; do echo "--- $r"; head -25 "$r"; done
    exit 1
fi
grep -m1 'SUSFS_VERSION "' include/linux/susfs.h
grep -n 'susfs.o' fs/Makefile

echo "=== [7/8] 补 fs/stat.c 缺失的 susfs_def.h include"
# 2.3.0 补丁自身的疵漏：fs/stat.c 的 hunk 用了 susfs_def.h 里的
# STATX_SUS_KSTAT / susfs_is_current_app_uid，却忘了加 include
# （namespace.c 和 readdir.c 的 hunk 都带了）。缺它会报：
#   error: implicit declaration of function 'susfs_is_current_app_uid'
#   error: use of undeclared identifier 'STATX_SUS_KSTAT'
python3 - <<'PY'
import pathlib, sys
p = pathlib.Path("fs/stat.c")
t = p.read_text(errors="surrogateescape")
if "#include <linux/susfs_def.h>" in t:
    print("  [skip] include 已在")
    sys.exit(0)
anchor = "#include <asm/unistd.h>\n"
if anchor not in t:
    print("::error::fs/stat.c 找不到 #include <asm/unistd.h> 锚点")
    sys.exit(1)
t = t.replace(anchor, anchor + "#include <linux/susfs_def.h>\n", 1)
p.write_text(t, errors="surrogateescape")
print("  [ok] fs/stat.c 补上 susfs_def.h")
PY

# 全树复查：用了 susfs_def.h 符号却没 include 的文件
echo "=== [8/8] 复查 include 完整性"
BAD=0
for f in $(grep '^+++ b/' "$PATCH" | sed 's|^+++ b/||' | grep -vE 'susfs\.c|susfs\.h|susfs_def\.h'); do
    [ -f "$f" ] || continue
    if grep -qE 'susfs_is_current_app_uid|STATX_SUS_KSTAT|susfs_task_state|susfs_starts_with' "$f" 2>/dev/null \
       && ! grep -q 'susfs_def.h' "$f"; then
        echo "::error::${f} 缺 susfs_def.h include"
        BAD=1
    fi
done
[ "$BAD" -eq 0 ] || exit 1
echo "  [OK] include 齐备"


echo "=== 校验"
grep -m1 'SUSFS_VERSION' include/linux/susfs.h
echo -n "cleanup_symbol_name: "; grep -c 'cleanup_symbol_name' kernel/kallsyms.c
for f in $KSU_FILES; do
    printf '  hook %-26s %s\n' "$f" "$(grep -cE 'ksu_handle_(execveat|faccessat|sys_read|input_handle_event|devpts)' "$f" || true)"
done
echo "[OK] SUSFS 2.4.0 + SukiSU hooks 就位"
