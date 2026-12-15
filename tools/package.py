#!/usr/bin/env python3
"""自包含的 FPK 打包器。

为什么不用 fn-fpk-builder-skill：公开仓库的 CI 不该依赖别人的仓库。
这里把必要的那一步重做一遍——隔离 staging → 合并架构 overlay → 改写 manifest →
调 fnpack → 解包复核，逻辑与本机一直使用的 skill 流程等价，
产物可以用 skill 的 inspect 再做一次交叉验证。

只用标准库；fnpack 由调用方通过 --fnpack 或 FNPACK_BIN 指定。

用法：
    tools/package.py --fnpack /path/to/fnpack --out dist --arch both
"""

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ARCH_TO_PLATFORM = {"amd64": "x86", "arm64": "arm"}

# 这些文件不允许出现在包里：本机元数据、版本库、密钥
FORBIDDEN_NAMES = {".DS_Store", ".git", ".env", "id_rsa", "id_ed25519"}
FORBIDDEN_SUFFIXES = (".fpk", ".pem", ".key")

REQUIRED_OUTER = ("manifest", "app.tgz", "config/privilege", "config/resource",
                  "ICON.PNG", "ICON_256.PNG", "cmd/main", "cmd/install_init",
                  "cmd/install_callback", "cmd/upgrade_init", "cmd/upgrade_callback",
                  "cmd/uninstall_init", "cmd/uninstall_callback",
                  "cmd/config_init", "cmd/config_callback")


class PackageError(Exception):
    pass


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


MANIFEST_LINE = r"^(%s\s*=\s*)(\S.*?)\s*$"


def manifest_get(text, key):
    m = re.search(MANIFEST_LINE % key, text, re.MULTILINE)
    return m.group(2) if m else None


def manifest_set(text, key, value):
    pattern = MANIFEST_LINE % key
    if not re.search(pattern, text, re.MULTILINE):
        raise PackageError("manifest 里没有 %s 字段，无法改写" % key)
    return re.sub(pattern, lambda m: m.group(1) + value, text, count=1, flags=re.MULTILINE)


def copy_project(project, stage):
    """复制公共包骨架，顺手拒掉本机垃圾文件与密钥。"""
    if not os.path.isdir(project):
        raise PackageError("项目目录不存在：%s" % project)
    for dirpath, dirnames, filenames in os.walk(project):
        dirnames[:] = [d for d in dirnames if d not in (".git", "__pycache__")]
        rel_dir = os.path.relpath(dirpath, project)
        target_dir = stage if rel_dir == "." else os.path.join(stage, rel_dir)
        os.makedirs(target_dir, exist_ok=True)
        for name in filenames:
            if name in FORBIDDEN_NAMES or name.endswith(FORBIDDEN_SUFFIXES):
                raise PackageError("源目录里有不该进包的文件：%s"
                                   % os.path.join(dirpath, name))
            src = os.path.join(dirpath, name)
            dst = os.path.join(target_dir, name)
            shutil.copy2(src, dst)
            # cmd/ 下的脚本必须是可执行位，否则设备上跑不起来
            if rel_dir == "cmd" or rel_dir.startswith("cmd" + os.sep):
                os.chmod(dst, 0o755)


def apply_overlay(overlay, stage, arch):
    """把架构专属文件盖到 staging 上，拒绝任何越界路径。"""
    if not os.path.isdir(overlay):
        raise PackageError("overlay 不存在：%s" % overlay)
    stage_real = os.path.realpath(stage)
    applied = []
    for dirpath, _, filenames in os.walk(overlay):
        for name in filenames:
            src = os.path.join(dirpath, name)
            rel = os.path.relpath(src, overlay)
            if rel.startswith("..") or os.path.isabs(rel):
                raise PackageError("overlay 里有越界路径：%s" % rel)
            dst = os.path.join(stage, rel)
            if os.path.realpath(os.path.dirname(dst)) != os.path.join(
                    stage_real, os.path.dirname(rel) if os.path.dirname(rel) else ""):
                raise PackageError("overlay 目标越出 staging：%s" % rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
            os.chmod(dst, 0o755 if os.stat(src).st_mode & 0o111 else 0o644)
            applied.append(rel)
    if not applied:
        raise PackageError("%s 的 overlay 是空的" % arch)
    return applied


def elf_arch(head):
    """读 ELF 头判断架构：'amd64' / 'arm64' / 'other'；非 ELF 返回 None。"""
    if len(head) < 20 or head[:4] != b"\x7fELF":
        return None
    little = head[5] == 1
    machine = int.from_bytes(head[18:20], "little" if little else "big")
    return {62: "amd64", 183: "arm64"}.get(machine, "other")


def classify(head):
    if head[:4] == b"\x7fELF":
        return "elf"
    if head[:4] in (b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe",
                    b"\xca\xfe\xba\xbe", b"\xcf\xfa\xed\xfe"):
        return "macho"
    if head[:2] == b"MZ":
        return "pe"
    return "text"


class _BytesReader(object):
    def __init__(self, data):
        self._data = data
        self._pos = 0

    def read(self, n=-1):
        if n is None or n < 0:
            chunk = self._data[self._pos:]
            self._pos = len(self._data)
            return chunk
        chunk = self._data[self._pos:self._pos + n]
        self._pos += len(chunk)
        return chunk

    def seek(self, offset, whence=0):
        if whence == 0:
            self._pos = offset
        elif whence == 1:
            self._pos += offset
        else:
            self._pos = len(self._data) + offset
        return self._pos

    def tell(self):
        return self._pos


def audit_fpk(path, arch, expect_platform):
    """解包复核：结构、checksum、原生二进制架构、可疑条目。"""
    problems = []
    with tarfile.open(path, "r:gz") as outer:
        names = outer.getnames()
        for need in REQUIRED_OUTER:
            if need not in names:
                problems.append("外层缺少 %s" % need)
        for name in names:
            if os.path.basename(name) in FORBIDDEN_NAMES:
                problems.append("包里混进了 %s" % name)
            if name.startswith("/") or ".." in name.split("/"):
                problems.append("包内有越界路径：%s" % name)

        manifest_text = outer.extractfile("manifest").read().decode("utf-8")
        declared = manifest_get(manifest_text, "checksum")
        platform = manifest_get(manifest_text, "platform")
        app_tgz = outer.extractfile("app.tgz").read()

    actual = hashlib.md5(app_tgz).hexdigest()
    if declared != actual:
        problems.append("manifest.checksum(%s) != app.tgz md5(%s)" % (declared, actual))
    if platform != expect_platform:
        problems.append("manifest.platform=%s，期望 %s" % (platform, expect_platform))

    native = []
    with tarfile.open(fileobj=_BytesReader(app_tgz), mode="r:gz") as inner:
        for member in inner.getmembers():
            if member.issym():
                if os.path.isabs(member.linkname) or member.linkname.startswith(".."):
                    problems.append("符号链接可能越界：%s -> %s"
                                    % (member.name, member.linkname))
                continue
            if not member.isfile():
                continue
            with inner.extractfile(member) as f:
                head = f.read(64)
            kind = classify(head)
            if kind == "macho":
                problems.append("Mach-O 不能进 Linux 包：%s" % member.name)
            elif kind == "pe":
                problems.append("PE 不能进 Linux 包：%s" % member.name)
            elif kind == "elf":
                got = elf_arch(head)
                native.append((member.name, got))
                if got != arch:
                    problems.append("ELF 架构不符：%s 是 %s，目标 %s"
                                    % (member.name, got, arch))
    return problems, native


def build_one(arch, project, overlay, fnpack, out_dir, version_override):
    platform = ARCH_TO_PLATFORM[arch]
    work = tempfile.mkdtemp(prefix="fpk-%s-" % arch)
    stage = os.path.join(work, "stage")
    out = os.path.join(work, "out")
    os.makedirs(stage)
    os.makedirs(out)
    try:
        copy_project(project, stage)
        applied = apply_overlay(overlay, stage, arch)

        manifest_path = os.path.join(stage, "manifest")
        text = open(manifest_path, encoding="utf-8").read()
        appname = manifest_get(text, "appname")
        version = version_override or manifest_get(text, "version")
        if not appname or not version:
            raise PackageError("manifest 缺少 appname 或 version")
        text = manifest_set(text, "platform", platform)
        if version_override:
            text = manifest_set(text, "version", version_override)
        open(manifest_path, "w", encoding="utf-8").write(text)

        proc = subprocess.run([fnpack, "build", "--directory", stage],
                              cwd=out, capture_output=True, text=True)
        if proc.returncode != 0:
            raise PackageError("fnpack 失败（%d）：%s%s"
                               % (proc.returncode, proc.stdout.strip(), proc.stderr.strip()))
        produced = [n for n in os.listdir(out) if n.endswith(".fpk")]
        if len(produced) != 1:
            raise PackageError("fnpack 应产出 1 个 .fpk，实际 %d 个：%s" % (len(produced), produced))

        final_name = "%s-%s-fnos-%s.fpk" % (appname, version, arch)
        final_path = os.path.join(out_dir, final_name)
        shutil.move(os.path.join(out, produced[0]), final_path)

        problems, native = audit_fpk(final_path, arch, platform)
        if problems:
            raise PackageError("%s 审计未通过：\n  - %s"
                               % (final_name, "\n  - ".join(problems)))

        digest = sha256_of(final_path)
        with open(final_path + ".sha256", "w", encoding="utf-8") as f:
            f.write("%s  %s\n" % (digest, final_name))
        print("OK  %s" % final_path)
        print("    sha256=%s" % digest)
        print("    platform=%s  原生二进制=%s  覆盖=%s"
              % (platform,
                 ", ".join("%s(%s)" % (n, a) for n, a in native) or "无",
                 ", ".join(applied)))
        return final_path
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description="打包 fnOS FPK（自包含）")
    parser.add_argument("--project", default=os.path.join(ROOT, "package"))
    parser.add_argument("--out", default=os.path.join(ROOT, "dist"))
    parser.add_argument("--arch", default="both", choices=("amd64", "arm64", "both"))
    parser.add_argument("--overlay-amd64", default=os.path.join(ROOT, "overlay-amd64"))
    parser.add_argument("--overlay-arm64", default=os.path.join(ROOT, "overlay-arm64"))
    parser.add_argument("--fnpack", default=os.environ.get("FNPACK_BIN", ""))
    parser.add_argument("--version", default="", help="覆盖 manifest 版本（一般不用）")
    args = parser.parse_args()

    fnpack = args.fnpack
    if not fnpack:
        raise SystemExit("package: 未指定 fnpack，请用 --fnpack 或设置 FNPACK_BIN")
    if not (os.path.isfile(fnpack) and os.access(fnpack, os.X_OK)):
        raise SystemExit("package: fnpack 不可执行：%s" % fnpack)

    os.makedirs(args.out, exist_ok=True)
    targets = ["amd64", "arm64"] if args.arch == "both" else [args.arch]
    overlays = {"amd64": args.overlay_amd64, "arm64": args.overlay_arm64}
    try:
        for arch in targets:
            build_one(arch, args.project, overlays[arch], fnpack, args.out, args.version)
    except PackageError as exc:
        sys.stderr.write("package: %s\n" % exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
