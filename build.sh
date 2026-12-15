#!/usr/bin/env bash
# 一键构建：推进版本 → 取 dufs 二进制 → 校验 → 交给 fn-fpk-builder-skill 打包并审计。
#
# 版本规则（详见 README）：fpk = <app.major>.<app.minor>.<patch>
#   - dufs 版本变了，patch 自动 +1
#   - 我们自己的逻辑变了，用 ./tools/bump.py --app minor|major 推进前两位
#
# 用法：
#   ./build.sh                     # 正常构建（自动跟随 dufs 版本）
#   ./build.sh --no-bump           # 不碰版本号，按 manifest 现值打包
#   ./build.sh --app minor         # 先推进逻辑小版本再构建
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_DIR="${SKILL_DIR:-$HOME/.dsh/skills/fn-fpk-builder-skill}"
FPK_PY="${SKILL_DIR}/scripts/fpk.py"
DIST="${ROOT}/dist"

APP_BUMP=""
DO_BUMP=1
while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-bump) DO_BUMP=0; shift ;;
    --app) APP_BUMP="${2:-}"; shift 2 ;;
    *) echo "未知参数：$1" >&2; exit 2 ;;
  esac
done

if [[ ! -f "$FPK_PY" ]]; then
  echo "找不到 fpk.py：$FPK_PY" >&2
  echo "请先安装 fn-fpk-builder-skill，或用 SKILL_DIR 指定其目录。" >&2
  exit 2
fi

echo "==> 1/4 版本推进"
if [[ "$DO_BUMP" == "1" ]]; then
  if [[ -n "$APP_BUMP" ]]; then
    python3 "${ROOT}/tools/bump.py" --app "$APP_BUMP"
  else
    python3 "${ROOT}/tools/bump.py" --sync
  fi
else
  echo "    已跳过（--no-bump），使用 manifest 现值"
fi
python3 "${ROOT}/tools/bump.py" --check

echo "==> 2/4 获取并校验 dufs 二进制"
"${ROOT}/tools/fetch-dufs.sh"

echo "==> 3/4 检查包内容"
for target in amd64 arm64; do
  [[ -x "${ROOT}/overlay-${target}/app/bin/dufs" ]] \
    || { echo "缺少 overlay-${target}/app/bin/dufs" >&2; exit 1; }
done
# 管理服务必须是纯脚本：一旦混进编译产物，就等于悄悄换了技术路线。
if find "${ROOT}/package/app/server" -type f ! -name '*.py' ! -name '*.html' | grep -q .; then
  echo "package/app/server 里出现了非脚本文件，请确认是否误引入二进制：" >&2
  find "${ROOT}/package/app/server" -type f ! -name '*.py' ! -name '*.html' >&2
  exit 1
fi
for f in "${ROOT}"/package/app/server/*.py; do
  python3 -c "import ast,sys; ast.parse(open(sys.argv[1]).read(), sys.argv[1])" "$f"
done
echo "    全部 Python 文件语法检查通过"

echo "==> 4/4 打包并审计（fnpack 1.2.3，隔离 staging）"
python3 "$FPK_PY" build \
  --project "${ROOT}/package" \
  --out "${DIST}" \
  --arch both \
  --overlay-amd64 "${ROOT}/overlay-amd64" \
  --overlay-arm64 "${ROOT}/overlay-arm64"

echo
echo "==> 产物"
ls -lh "${DIST}"/*.fpk "${DIST}"/*.sha256
