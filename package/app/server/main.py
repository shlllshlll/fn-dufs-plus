#!/usr/bin/env python3
"""dufsplus 管理服务入口。

纯标准库实现，目标运行环境是飞牛 fnOS 自带的 /usr/bin/python3（Debian 12，实测 3.11）。
刻意不声明 install_dep_apps，也不依赖任何第三方包：装机即用。

进程模型：
  cmd/main start  -> 拉起本进程 -> 本进程 fork dufs -> dufs 死则界面仍可用
这样只有一个 pid 文件，应用状态不会有第二套答案。
"""

import argparse
import os
import signal
import subprocess
import sys
import threading
import time

import config as config_mod
import dufs as dufs_mod
import web

APP_NAME = web.APP_NAME
APP_VERSION = web.APP_VERSION


def log(msg):
    sys.stdout.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    sys.stdout.flush()


def env_or(name, default=""):
    value = os.environ.get(name)
    return value if value else default


def fail(msg):
    sys.stderr.write("[dufsplus] %s\n" % msg)
    sys.stderr.flush()
    sys.exit(1)


def existing_volumes():
    """系统没给授权目录时，把存储卷根加进目录选择器当入口。

    真正的边界仍由内核 ACL 决定：读不到就是读不到，界面会如实报错。
    """
    found = []
    for i in range(1, 13):
        path = "/vol%d" % i
        if os.path.isdir(path):
            found.append(path)
    return found


def probe_dufs_version(binary):
    try:
        out = subprocess.run([binary, "--version"], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=5).stdout
        return out.decode("utf-8", "replace").strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def build_parser():
    parser = argparse.ArgumentParser(
        prog="dufsplus", description="DUFS Plus 管理服务")
    parser.add_argument("--prefix", default=env_or("DUFSPLUS_PREFIX", config_mod.DEFAULT_PREFIX))
    parser.add_argument("--appdest", default=env_or("TRIM_APPDEST"))
    parser.add_argument("--etc", default=env_or("TRIM_PKGETC"))
    parser.add_argument("--vardir", default=env_or("TRIM_PKGVAR"))
    parser.add_argument("--home", default=env_or("TRIM_PKGHOME"))
    parser.add_argument("--accessible", default=env_or("TRIM_DATA_ACCESSIBLE_PATHS"))
    parser.add_argument("--dufs", default="", help="dufs 可执行文件路径")
    parser.add_argument("--version", action="store_true", help="打印版本后退出")
    parser.add_argument("--init-config", dest="init_config", action="store_true",
                        help="按默认值初始化配置后退出（安装时使用）")
    parser.add_argument("--migrate", action="store_true",
                        help="读取并规范化现有配置后退出（升级时使用）")
    parser.add_argument("--root", default="", help="覆盖服务目录")
    parser.add_argument("--mode", default="", help="覆盖权限模式")
    return parser


def apply_overrides(cfg, root, mode):
    if root:
        cfg["root_path"] = root
    if mode:
        cfg["mode"] = mode
    return cfg


def reload_from_disk(ctx):
    """SIGHUP / 配置向导触发：重读配置并让 dufs 用新参数重跑。"""
    cfg, _ = config_mod.load(ctx.cfg_path, ctx.home_dir)
    config_mod.normalize(cfg)
    ctx.cfg = cfg
    argv = ctx.dufs_argv(cfg)
    # 授权目录可能同时变了（config_callback 会先落盘），一并刷新，否则界面里看不到新目录。
    ctx.refresh_browser()
    if ctx.supervisor.running() or not ctx.supervisor.stopped_by_user():
        ctx.supervisor.restart(cfg, cfg.get("root_path", ""), argv)


def main():
    parser = build_parser()
    args = parser.parse_args()

    if args.version:
        print("%s %s" % (APP_NAME, APP_VERSION))
        return 0

    if not args.appdest:
        fail("缺少应用目录：请通过 TRIM_APPDEST 环境变量或 --appdest 指定")
    if not args.etc:
        fail("缺少配置目录：请通过 TRIM_PKGETC 环境变量或 --etc 指定")
    if not args.vardir:
        fail("缺少数据目录：请通过 TRIM_PKGVAR 环境变量或 --vardir 指定")

    prefix = "/" + args.prefix.strip().strip("/")
    app_dest = os.path.abspath(args.appdest)
    etc_dir = os.path.abspath(args.etc)
    var_dir = os.path.abspath(args.vardir)
    home_dir = os.path.abspath(args.home) if args.home else ""
    cfg_path = os.path.join(etc_dir, "config.json")

    os.makedirs(etc_dir, exist_ok=True)
    os.makedirs(var_dir, exist_ok=True)

    dufs_bin = args.dufs or os.path.join(app_dest, "bin", "dufs")
    if not (os.path.isfile(dufs_bin) and os.access(dufs_bin, os.X_OK)):
        fail("dufs 二进制不可执行：%s" % dufs_bin)

    try:
        # 不把 home 当默认服务目录：装完应当由用户在已授权范围内显式选择。
        cfg, created = config_mod.load(cfg_path, "")
    except config_mod.ConfigError as exc:
        fail("读取配置失败：%s" % exc)

    # 安装 / 升级脚本的入口：所有 JSON 处理都在这里做，
    # 设备上不需要 jq、python 第三方库之类的东西。
    if args.init_config or args.migrate:
        apply_overrides(cfg, args.root, args.mode)
        try:
            config_mod.normalize(cfg)
        except config_mod.ConfigError as exc:
            fail("配置不合法：%s" % exc)
        try:
            config_mod.save(cfg, cfg_path)
        except OSError as exc:
            fail("写入配置失败：%s" % exc)
        print("config=%s root=%s mode=%s created=%s"
              % (cfg_path, cfg.get("root_path", ""), cfg.get("mode"), created))
        return 0

    if created:
        try:
            config_mod.normalize(cfg)
            config_mod.save(cfg, cfg_path)
        except (config_mod.ConfigError, OSError) as exc:
            log("写入默认配置失败：%s" % exc)

    # 可浏览范围 = 授权目录 + 应用 home + 当前配置目录；没授权时退到存储卷根
    candidates = [p for p in (args.accessible or "").split(":") if p.strip()]
    if not candidates:
        candidates = existing_volumes()
    if home_dir:
        candidates.append(home_dir)
    candidates.append(cfg.get("root_path", ""))

    gateway_socket = os.path.join(app_dest, "app.sock")
    files_socket = os.path.join(app_dest, "files.sock")
    access_log = os.path.join(var_dir, "dufs.log")
    error_log = os.path.join(var_dir, "dufs.err.log")
    ui_path = os.path.join(app_dest, "server", "index.html")

    supervisor = dufs_mod.Supervisor(dufs_bin, files_socket, prefix + "/files",
                                     access_log, error_log)

    ctx = web.Context(
        prefix=prefix,
        app_dest=app_dest,
        etc_dir=etc_dir,
        var_dir=var_dir,
        home_dir=home_dir,
        cfg_path=cfg_path,
        gateway_socket=gateway_socket,
        files_socket=files_socket,
        files_prefix=prefix + "/files",
        dufs_bin=dufs_bin,
        access_log=access_log,
        error_log=error_log,
        ui_path=ui_path,
        dufs_version=probe_dufs_version(dufs_bin),
        cfg=cfg,
        supervisor=supervisor,
        browser=web.Browser(candidates),
        accessible_env=args.accessible,
    )

    # dufs 起不来不能拖垮管理服务：否则用户改错目录后，连修配置的界面都打不开。
    root = cfg.get("root_path", "")
    if root:
        argv = ctx.dufs_argv()
        try:
            supervisor.start(cfg, root, argv)
            log("dufs 已启动：%s" % root)
        except (RuntimeError, OSError) as exc:
            log("dufs 启动失败（管理界面仍可用）：%s" % exc)
    else:
        log("尚未配置服务目录，dufs 暂不启动")

    if os.path.exists(gateway_socket):
        os.unlink(gateway_socket)
    try:
        server = web.ThreadingUnixHTTPServer(gateway_socket, web.Handler, ctx)
    except OSError as exc:
        supervisor.stop()
        fail("监听网关 socket 失败：%s" % exc)
    try:
        os.chmod(gateway_socket, 0o666)
    except OSError as exc:
        log("设置 socket 权限失败：%s" % exc)

    stop_event = threading.Event()
    hup_event = threading.Event()

    def on_term(signum, frame):
        stop_event.set()

    def on_hup(signum, frame):
        hup_event.set()

    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, on_hup)

    worker = threading.Thread(target=server.serve_forever,
                              kwargs={"poll_interval": 0.5}, daemon=True)
    worker.start()
    log("管理服务已就绪：%s -> %s" % (gateway_socket, prefix))

    while not stop_event.is_set():
        if hup_event.is_set():
            hup_event.clear()
            try:
                reload_from_disk(ctx)
                log("配置已重新加载")
            except (RuntimeError, OSError, config_mod.ConfigError) as exc:
                log("重新加载配置失败：%s" % exc)
        stop_event.wait(0.5)

    log("收到退出信号，正在停止 dufs")
    server.shutdown()
    server.server_close()
    supervisor.stop()
    if os.path.exists(gateway_socket):
        try:
            os.unlink(gateway_socket)
        except OSError:
            pass
    log("已退出")
    return 0


if __name__ == "__main__":
    sys.exit(main())
