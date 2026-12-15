#!/usr/bin/env python3
"""版本推进器。

规则（与 README「版本规则」一节一致）：

    fpk 版本 = <app.major>.<app.minor>.<patch>

    - patch 是"dufs 跟随计数"：versions.json 里的 dufs.version 一变，patch 就 +1，
      并且立即记账（dufs_shipped = 新版本），所以同一版本跑多次 build 不会重复 +1。
    - app.major / app.minor 是我们自己的逻辑版本，改逻辑时用 --app 推进，
      此时 patch 归零（新逻辑版本从 .0 开始，再按 dufs 变化递增）。

用法：

    tools/bump.py --sync            # 默认；build 时自动调用，幂等
    tools/bump.py --app minor       # 我们自己的逻辑升级：1.0.x -> 1.1.0
    tools/bump.py --app major       # 1.0.x -> 2.0.0
    tools/bump.py --patch           # 仅手动 +1（应急，平时不用）
    tools/bump.py --check           # 只比对不写盘；不一致退出 1，供 CI 用
    tools/bump.py --show            # 打印当前状态
"""

import argparse
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERSIONS_PATH = os.path.join(ROOT, "tools", "versions.json")
MANIFEST_PATH = os.path.join(ROOT, "package", "manifest")

# manifest 里是 `version               = 1.0.0` 这种对齐写法，改值时要保住缩进。
VERSION_LINE = re.compile(r"^(version\s*=\s*)(\S.*?)\s*$", re.MULTILINE)


def die(msg):
    sys.stderr.write("bump: %s\n" % msg)
    sys.exit(1)


def load_versions():
    try:
        with open(VERSIONS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except OSError as exc:
        die("读不到 versions.json：%s" % exc)
    except ValueError as exc:
        die("versions.json 不是合法 JSON：%s" % exc)
    for key in ("app", "dufs", "state"):
        if key not in data:
            die("versions.json 缺少 %s 段" % key)
    return data


def save_versions(data):
    tmp = VERSIONS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, VERSIONS_PATH)


def read_manifest_version():
    try:
        with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError as exc:
        die("读不到 manifest：%s" % exc)
    match = VERSION_LINE.search(text)
    if not match:
        die("manifest 里找不到 version 行")
    return match.group(2)


def write_manifest_version(version):
    with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
        text = f.read()
    if not VERSION_LINE.search(text):
        die("manifest 里找不到 version 行")
    new_text = VERSION_LINE.sub(lambda m: m.group(1) + version, text, count=1)
    if new_text == text:
        return False
    with open(MANIFEST_PATH, "w", encoding="utf-8") as f:
        f.write(new_text)
    return True


def compute(data, app_bump=None, force_patch=False):
    """算出目标版本，返回 (version, action, 说明)。不写盘。"""
    dufs_now = str(data["dufs"]["version"])
    state = data.setdefault("state", {})
    dufs_prev = state.get("dufs_shipped")
    patch = int(state.get("patch", 0))
    major = int(data["app"]["major"])
    minor = int(data["app"]["minor"])

    if app_bump == "major":
        major += 1
        minor = 0
        patch = 0
        return "%d.%d.%d" % (major, minor, patch), "app-major", \
            "应用逻辑大版本 +1，patch 归零"
    if app_bump == "minor":
        minor += 1
        patch = 0
        return "%d.%d.%d" % (major, minor, patch), "app-minor", \
            "应用逻辑小版本 +1，patch 归零"

    if dufs_prev != dufs_now:
        patch += 1
        return "%d.%d.%d" % (major, minor, patch), "dufs-bump", \
            "dufs %s -> %s，patch +1" % (dufs_prev or "<未记录>", dufs_now)

    if force_patch:
        patch += 1
        return "%d.%d.%d" % (major, minor, patch), "manual-patch", "手动 patch +1"

    return "%d.%d.%d" % (major, minor, patch), "unchanged", \
        "dufs 未变（%s），版本不动" % dufs_now


def commit(data, version, action):
    """把新版本写进 versions.json（含 app 段）与 manifest。

    注意 app.major / app.minor 也必须落盘：--app 推进只改内存里的返回值，
    不写回的话下一次计算会退回旧值。
    """
    state = data.setdefault("state", {})
    parts = version.split(".")
    data["app"]["major"] = int(parts[0])
    data["app"]["minor"] = int(parts[1])
    state["patch"] = int(parts[2])
    state["fpk_version"] = version
    state["dufs_shipped"] = str(data["dufs"]["version"])
    save_versions(data)
    changed = write_manifest_version(version)
    return changed


def main():
    parser = argparse.ArgumentParser(description="按 dufs 版本推进 fpk 版本")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--sync", action="store_true", help="跟随 dufs 版本（默认）")
    group.add_argument("--app", choices=("major", "minor"), help="推进我们自己的逻辑版本")
    group.add_argument("--patch", action="store_true", dest="force_patch",
                       help="手动把 patch +1")
    group.add_argument("--check", action="store_true", help="只比对，不写盘")
    group.add_argument("--show", action="store_true", help="打印当前状态")
    args = parser.parse_args()

    data = load_versions()
    manifest_version = read_manifest_version()

    if args.show:
        print("app:       %s.%s" % (data["app"]["major"], data["app"]["minor"]))
        print("dufs:      %s（上次随包发布：%s）"
              % (data["dufs"]["version"], data["state"].get("dufs_shipped")))
        print("fpk:       manifest=%s  state=%s"
              % (manifest_version, data["state"].get("fpk_version")))
        return 0

    version, action, reason = compute(data, args.app, args.force_patch)

    if args.check:
        if manifest_version != version:
            sys.stderr.write(
                "bump: 版本不一致 —— manifest=%s，按规则应为 %s（%s）。"
                "跑一次 tools/bump.py --sync 修正。\n"
                % (manifest_version, version, reason))
            return 1
        print("bump: 版本一致 %s（%s）" % (version, reason))
        return 0

    changed = commit(data, version, action)
    suffix = "" if changed else "（manifest 已是该版本）"
    print("bump: %s -> %s｜%s%s" % (manifest_version, version, reason, suffix))
    return 0


if __name__ == "__main__":
    sys.exit(main())
