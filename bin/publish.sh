#!/usr/bin/env bash
# ============================================================================
#  bin 分支 · 更新二进制脚本
# ============================================================================
#  用法:
#      ./publish.sh                       # 从当前目录拷入（有哪份拷哪份）
#      ./publish.sh --from ~/Downloads    # 从指定目录拷入
#      ./publish.sh --no-push             # 只提交，不推送（自己检查后再推）
#
#  拷进来的文件名必须是下面这三个（中文名是程序运行时认的名字）：
#      sg350h-mtd7.bin
#      sg350h过渡固件.itb.bin
#      hx5过渡固件.itb.bin
#
#  推送后 GitHub Actions 会自动重建 bin-latest Release。
# ============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BR_ROOT="$(git -C "$SCRIPT_DIR" rev-parse --show-toplevel)"
cd "$BR_ROOT"          # 本脚本放在 bin/ 里，但拷贝目标是分支根下的 bin/

SRC_DIR="."
NO_PUSH=0
WANT=("sg350h-mtd7.bin" "sg350h过渡固件.itb.bin" "hx5过渡固件.itb.bin")

while [ $# -gt 0 ]; do
    case "$1" in
        --from) [ $# -ge 2 ] || { echo "错误：--from 后面要跟目录" >&2; exit 1; }
                SRC_DIR="$2"; shift 2 ;;
        --no-push) NO_PUSH=1; shift ;;
        -h|--help) sed -n '/^#  用法:/,/^# ===/p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' | sed '$d'; exit 0 ;;
        *) echo "错误：未知参数 $1" >&2; exit 1 ;;
    esac
done

[ -d "$SRC_DIR" ] || { echo "错误：源目录不存在：$SRC_DIR" >&2; exit 1; }

branch="$(git rev-parse --abbrev-ref HEAD)"
[ "$branch" = "bin" ] || { echo "错误：当前分支是 '$branch'，请切到 bin 分支再跑" >&2; exit 1; }

mkdir -p bin
found=0
for name in "${WANT[@]}"; do
    if [ -f "$SRC_DIR/$name" ]; then
        cp -f "$SRC_DIR/$name" "bin/$name"
        printf '  拷入 %-28s %s 字节\n' "$name" "$(wc -c < "bin/$name" | tr -d ' ')"
        found=$((found + 1))
    else
        printf '  跳过 %-28s（源目录里没有）\n' "$name"
    fi
done
[ "$found" -gt 0 ] || { echo "错误：源目录里一个都没找到：$SRC_DIR" >&2; exit 1; }

git add bin
if git diff --cached --quiet; then
    echo "  内容没有变化，无需提交"
else
    git commit -m "bin: 更新二进制（$(date '+%Y-%m-%d %H:%M')）"
fi

if [ "$NO_PUSH" -eq 1 ]; then
    echo "  --no-push：没有推送。手动推送：git push origin bin"
    exit 0
fi

git push origin bin
echo "  已推送 bin 分支，Actions 会重建 bin-latest Release："
echo "  https://github.com/xe5700/xg-040g-md-auto-flash-uboot/releases/tag/bin-latest"
