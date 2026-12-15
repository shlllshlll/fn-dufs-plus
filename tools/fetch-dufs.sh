#!/usr/bin/env bash
# 拉取 dufs 静态二进制（Linux musl），校验 SHA-256 后放进各架构 overlay。
#
# 版本与哈希的唯一来源是 tools/versions.json —— 升 dufs 时只改那个文件，
# 本脚本不再内嵌任何"魔法数字"，避免两处版本号互相追不上。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSIONS="${ROOT}/tools/versions.json"
CACHE="${ROOT}/build/cache"
PINS="${CACHE}/pins.txt"

mkdir -p "$CACHE"

if [[ ! -f "$VERSIONS" ]]; then
  echo "[dufs] 找不到 $VERSIONS" >&2
  exit 1
fi

# 用 python3 读 JSON（构建机本来就需要 python3 来跑 fnpack 的封装与 bump 脚本）。
python3 - "$VERSIONS" >"$PINS" <<'PY'
import json, sys

with open(sys.argv[1], "r", encoding="utf-8") as f:
    data = json.load(f)

dufs = data["dufs"]
version = dufs["version"]
for arch in ("amd64", "arm64"):
    entry = dufs["assets"][arch]
    print("%s:%s:%s:%s" % (arch, entry["asset"], entry["sha256"], version))
PY

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | awk '{print $1}'
  else shasum -a 256 "$1" | awk '{print $1}'; fi
}

# bash 的 read 在 EOF 时会把变量清空，所以版本号另存一份再用于收尾输出。
LAST_VERSION="?"
while IFS=: read -r target asset want_sha version; do
  [[ -n "$target" ]] || continue
  LAST_VERSION="$version"

  dest_dir="${ROOT}/overlay-${target}/app/bin"
  mkdir -p "$dest_dir"

  archive="${CACHE}/${asset}-v${version}.tar.gz"
  url="https://github.com/sigoden/dufs/releases/download/v${version}/dufs-v${version}-${asset}.tar.gz"

  if [[ ! -f "$archive" ]]; then
    echo "[dufs] downloading ${url}"
    curl -fsSL --retry 3 -o "${archive}.part" "$url"
    mv "${archive}.part" "$archive"
  else
    echo "[dufs] cached ${archive}"
  fi

  got_sha="$(sha256_of "$archive")"
  if [[ "$got_sha" != "$want_sha" ]]; then
    echo "[dufs] SHA-256 MISMATCH for ${asset} v${version}" >&2
    echo "  expected: $want_sha" >&2
    echo "  actual:   $got_sha" >&2
    rm -f "$archive"
    exit 1
  fi
  echo "[dufs] sha256 ok: ${got_sha}"

  tmp_extract="$(mktemp -d)"
  tar -xzf "$archive" -C "$tmp_extract"
  install -m 0755 "${tmp_extract}/dufs" "${dest_dir}/dufs"
  rm -rf "$tmp_extract"

  # 直接读文件头判断架构，别信文件名。
  if command -v file >/dev/null 2>&1; then
    file_out="$(file -b "${dest_dir}/dufs")"
    echo "[dufs] ${target}: ${file_out}"
    case "$target" in
      amd64) echo "$file_out" | grep -q "x86-64" || { echo "[dufs] 期望 x86-64 ELF" >&2; exit 1; } ;;
      arm64) echo "$file_out" | grep -q "aarch64" || { echo "[dufs] 期望 aarch64 ELF" >&2; exit 1; } ;;
    esac
    echo "$file_out" | grep -qi "ELF" || { echo "[dufs] 不是 ELF 二进制" >&2; exit 1; }
    if echo "$file_out" | grep -qi "dynamically linked"; then
      echo "[dufs] 期望静态链接，实际是动态链接" >&2
      exit 1
    fi
  fi

  echo "[dufs] installed ${dest_dir}/dufs"
done <"$PINS"

echo "[dufs] done: v${LAST_VERSION} for amd64 + arm64"
