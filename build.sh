#!/usr/bin/env bash
# 一键构建：推进版本 → 取 dufs 二进制 → 校验 → 隔离 staging 打包 → 解包复核。
#
# 版本规则（详见 README）：fpk = <app.major>.<app.minor>.<patch>
#   - dufs 版本变了，patch 自动 +1
#   - 我们自己的逻辑变了，用 ./build.sh --app minor|major 推进前两位
#
# 用法：
#   ./build.sh                    # 正常构建（自动跟随 dufs 版本）
#   ./build.sh --no-bump          # 不碰版本号（CI 用，避免在流水线里改文件）
#   ./build.sh --app minor        # 先推进逻辑小版本再构建
#   ./build.sh --fnpack /path     # 指定 fnpack（CI 用环境变量 FNPACK_BIN）
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DIST="${ROOT}/dist"

APP_BUMP=""
DO_BUMP=1
FNPACK_ARG=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-bump) DO_BUMP=0; shift ;;
    --app) APP_BUMP="${2:-}"; shift 2 ;;
    --fnpack) FNPACK_ARG="${2:-}"; shift 2 ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    *) echo "未知参数：$1" >&2; exit 2 ;;
  esac
done

# ---- fnpack 解析：显式参数 > FNPACK_BIN > PATH > 本机 skill 缓存 ----
resolve_fnpack() {
  if [[ -n "$FNPACK_ARG" ]]; then echo "$FNPACK_ARG"; return; fi
  if [[ -n "${FNPACK_BIN:-}" ]]; then echo "$FNPACK_BIN"; return; fi
  if command -v fnpack >/dev/null 2>&1; then command -v fnpack; return; fi
  local cached
  cached="$(ls -1 "${HOME}/.cache/fn-fpk-builder-skill/fnpack/1.2.3"/*/fnpack 2>/dev/null | head -n 1 || true)"
  if [[ -n "$cached" ]]; then echo "$cached"; return; fi
  return 1
}

FNPACK="$(resolve_fnpack || true)"
if [[ -z "$FNPACK" || ! -x "$FNPACK" ]]; then
  cat >&2 <<'MSG'
找不到可用的 fnpack（1.2.3）。三种任选：
  1) 装 fn-fpk-builder-skill 后跑 python3 <skill>/scripts/fpk.py toolchain --install
  2) 下载官方二进制后用 --fnpack 指定
  3) 设置环境变量 FNPACK_BIN
MSG
  exit 2
fi

echo "==> 1/4 版本推进（fnpack: ${FNPACK}）"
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

echo "==> 4/4 打包并审计（隔离 staging）"
python3 "${ROOT}/tools/package.py" --fnpack "$FNPACK" --out "$DIST" --arch both

echo
echo "==> 产物"
ls -lh "${DIST}"/*.fpk "${DIST}"/*.sha256
