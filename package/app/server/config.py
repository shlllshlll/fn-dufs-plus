"""配置模型。

设计原则：config.json 是唯一事实来源，dufs 的启动参数由它渲染成 argv。
只暴露真正有意义的选项；bind / path-prefix / tls / assets 这类由服务端固定，
避免用户把自己锁在无法访问的状态里。

只依赖标准库，目标运行环境是飞牛 fnOS 自带的 python3（Debian 12，实测 3.11）。
"""

import json
import os
import tempfile

CONFIG_VERSION = 1

# 与 manifest 里的 gatewayPrefix 保持一致，web.py 会再次确认。
DEFAULT_PREFIX = "/app/dufsplus"

DEFAULT_HIDDEN = ".DS_Store,.git,@eaDir,#recycle,#snapshot"


def default_config(root=""):
    """出厂默认：只读 + 开启 render-try-index。

    render-try-index 是这个应用存在的理由，所以默认必须是它。
    """
    return {
        "version": CONFIG_VERSION,
        "root_path": root,
        "mode": "readonly",
        "render": "try_index",
        "hidden": DEFAULT_HIDDEN,
        "allow_search": True,
        "allow_archive": True,
        "allow_hash": True,
        "allow_upload": False,
        "allow_delete": False,
        "allow_symlink": False,
        "enable_cors": False,
        "compress": "low",
        "log_format": "",
        "auth_enabled": False,
        "auth_user": "",
        "auth_password": "",
        "auth_readonly": True,
        "auth_rules": "",
    }


def load(path, fallback_root=""):
    """读取配置；不存在时返回默认值并标记 created。"""
    cfg = default_config(fallback_root)
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = f.read()
    except FileNotFoundError:
        return cfg, True
    except OSError as exc:
        raise ConfigError("读取配置失败：%s" % exc)

    try:
        loaded = json.loads(raw)
    except ValueError as exc:
        raise ConfigError("配置文件不是合法 JSON：%s" % exc)
    if not isinstance(loaded, dict):
        raise ConfigError("配置文件顶层必须是对象")

    # 只接受已知键，避免历史残留字段被悄悄带进 argv。
    for key in cfg:
        if key in loaded:
            cfg[key] = loaded[key]
    if not isinstance(cfg.get("version"), int) or not cfg["version"]:
        cfg["version"] = CONFIG_VERSION
    return cfg, False


def save(cfg, path):
    """原子写入：先写临时文件再 rename，掉电也不会留下半个 JSON。"""
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".config-", dir=directory or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.chmod(tmp, 0o640)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class ConfigError(Exception):
    pass


def normalize(cfg):
    """把配置收敛到合法取值，并解除互相矛盾的组合。

    UI 的校验不是安全边界，服务端必须自己再判一遍。
    """
    root = str(cfg.get("root_path") or "").strip()
    cfg["root_path"] = root

    mode = cfg.get("mode") or "readonly"
    if mode not in ("readonly", "write"):
        raise ConfigError("未知的权限模式：%r" % (mode,))
    cfg["mode"] = mode

    render = cfg.get("render") or "try_index"
    if render not in ("try_index", "index", "spa"):
        raise ConfigError("未知的渲染模式：%r" % (render,))
    cfg["render"] = render

    compress = cfg.get("compress") or "low"
    if compress not in ("none", "low", "medium", "high"):
        raise ConfigError("未知的压缩级别：%r" % (compress,))
    cfg["compress"] = compress

    # 布尔项统一成真正的 bool，防止前端传 "true"/"false" 字符串。
    for key in ("allow_search", "allow_archive", "allow_hash", "allow_upload",
                "allow_delete", "allow_symlink", "enable_cors",
                "auth_enabled", "auth_readonly"):
        cfg[key] = bool(cfg.get(key))

    # 只读档位权威地关掉写能力；可写档位权威地打开上传与删除。
    if cfg["mode"] == "readonly":
        cfg["allow_upload"] = False
        cfg["allow_delete"] = False
        cfg["allow_symlink"] = False
    else:
        cfg["allow_upload"] = True
        cfg["allow_delete"] = True

    # --hidden 只匹配文件名，不接受路径、换行、绝对路径写法。
    cleaned = []
    for part in str(cfg.get("hidden") or "").split(","):
        part = part.strip()
        if not part or any(ch in part for ch in "\n\r\x00"):
            continue
        if part.startswith("/") or "/" in part:
            continue
        cleaned.append(part)
    cfg["hidden"] = ",".join(cleaned)

    # dufs 的日志格式是单行模板，换行会破坏日志结构。
    cfg["log_format"] = str(cfg.get("log_format") or "").replace("\n", " ")

    cfg["auth_user"] = str(cfg.get("auth_user") or "").strip()
    cfg["auth_password"] = str(cfg.get("auth_password") or "")
    cfg["auth_rules"] = str(cfg.get("auth_rules") or "").strip()

    if cfg["auth_enabled"] and not cfg["auth_rules"]:
        if not cfg["auth_user"]:
            raise ConfigError("开启鉴权时必须填写用户名")
        # 规则串用 ":" 和 "@" 分隔，用户名里混进这两个字符会破坏规则语义。
        if ":" in cfg["auth_user"] or "@" in cfg["auth_user"]:
            raise ConfigError("用户名不能包含 : 或 @")
        if any(ch in cfg["auth_password"] for ch in "\n\r\x00"):
            raise ConfigError("密码不能包含换行")

    cfg["version"] = CONFIG_VERSION
    return cfg


def auth_rules(cfg):
    """返回需要传给 dufs 的 --auth 规则列表。"""
    if not cfg.get("auth_enabled"):
        return []
    if cfg.get("auth_rules"):
        return [line.strip() for line in cfg["auth_rules"].splitlines() if line.strip()]
    perm = "/" if cfg.get("auth_readonly") else "/:rw"
    return ["%s:%s@%s" % (cfg["auth_user"], cfg["auth_password"], perm)]


def dufs_argv(cfg, root, socket_path, prefix, log_path):
    """把配置渲染成 dufs 的 argv。

    用 argv 而不是 YAML 配置：不经过任何引号解析，路径里带空格或引号也不会变形。
    """
    argv = [root, "--bind", socket_path, "--path-prefix", prefix]

    render = cfg.get("render")
    if render == "try_index":
        argv.append("--render-try-index")
    elif render == "index":
        argv.append("--render-index")
    elif render == "spa":
        argv.append("--render-spa")

    if cfg.get("hidden"):
        argv += ["--hidden", cfg["hidden"]]
    if cfg.get("allow_upload"):
        argv.append("--allow-upload")
    if cfg.get("allow_delete"):
        argv.append("--allow-delete")
    if cfg.get("allow_search"):
        argv.append("--allow-search")
    if cfg.get("allow_archive"):
        argv.append("--allow-archive")
    if cfg.get("allow_hash"):
        argv.append("--allow-hash")
    if cfg.get("allow_symlink"):
        argv.append("--allow-symlink")
    if cfg.get("enable_cors"):
        argv.append("--enable-cors")
    if cfg.get("compress"):
        argv += ["--compress", cfg["compress"]]
    if log_path:
        argv += ["--log-file", log_path]
    if cfg.get("log_format"):
        argv += ["--log-format", cfg["log_format"]]
    for rule in auth_rules(cfg):
        argv += ["--auth", rule]
    return argv


def redacted_argv(cfg, root, socket_path, prefix, log_path):
    """给界面展示用：口令替换掉，其余保持原样。"""
    argv = dufs_argv(cfg, root, socket_path, prefix, log_path)
    out = list(argv)
    for i in range(len(out) - 1):
        if out[i] == "--auth":
            value = out[i + 1]
            at = value.find("@")
            out[i + 1] = ("<账号>:<口令>" + value[at:]) if at >= 0 else "<已隐去>"
    return out
