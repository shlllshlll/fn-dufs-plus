"""HTTP 层：设置页、管理 API、以及把 /files/* 反代给 dufs。

一个网关前缀只能对应一个 socket、一个进程，所以这里必须同时伺候：
  <prefix>/            设置页（静态 HTML）
  <prefix>/admin       同一页面的别名入口
  <prefix>/api/...     管理接口
  <prefix>/files/...   原样转给 dufs
"""

import http.client
import http.server
import json
import os
import socketserver
import time
import urllib.parse

import config as config_mod
import dufs as dufs_mod
from browse import Browser, BrowseError, volume_roots

APP_NAME = "dufsplus"
APP_VERSION = "1.0.0"

# 逐跳头不能透传，否则会破坏新连接上的语义。
HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade",
}


class Context(object):
    """把运行期依赖集中在一处，handler 只读它。"""

    def __init__(self, **kw):
        self.prefix = kw["prefix"]
        self.app_dest = kw["app_dest"]
        self.etc_dir = kw["etc_dir"]
        self.var_dir = kw["var_dir"]
        self.home_dir = kw["home_dir"]
        self.cfg_path = kw["cfg_path"]
        self.gateway_socket = kw["gateway_socket"]
        self.files_socket = kw["files_socket"]
        self.files_prefix = kw["files_prefix"]
        self.dufs_bin = kw["dufs_bin"]
        self.access_log = kw["access_log"]
        self.error_log = kw["error_log"]
        self.ui_path = kw["ui_path"]
        self.dufs_version = kw["dufs_version"]
        self.cfg = kw["cfg"]
        self.supervisor = kw["supervisor"]
        self.browser = kw["browser"]
        self.started_at = time.time()
        self.accessible_env = kw.get("accessible_env", "")

    def accessible_paths(self):
        """读取"当前"的授权目录。

        优先用 config_callback 落盘的文件：环境变量在进程启动后就固定了，
        用户新授权的目录只能通过这条旁路带进来。
        """
        path_file = os.path.join(self.var_dir, "accessible.paths")
        try:
            with open(path_file, "r", encoding="utf-8") as f:
                raw = f.read()
        except OSError:
            return None
        return [p for p in raw.replace("\n", ":").split(":") if p.strip()]

    def refresh_browser(self):
        """重建可浏览范围：授权目录 + home + 当前配置目录 + 存储卷入口。"""
        candidates = []
        from_file = self.accessible_paths()
        if from_file is None:
            candidates = [p for p in (self.accessible_env or "").split(":") if p.strip()]
        else:
            candidates = list(from_file)
        if self.home_dir:
            candidates.append(self.home_dir)
        candidates.append((self.cfg or {}).get("root_path", ""))
        candidates.extend(volume_roots())
        self.browser.set_candidates(candidates)
        return self

    def dufs_argv(self, cfg=None):
        """真实启动参数（含 --log-file）。

        注意：漏传日志路径会让 dufs 把访问日志打到 stderr，
        界面上的"访问日志"就永远是空的 —— 这里集中一处，避免各调用点再漏。
        """
        cfg = cfg or self.cfg
        return config_mod.dufs_argv(
            cfg, cfg.get("root_path", ""),
            self.files_socket, self.files_prefix, self.access_log)

    def display_argv(self):
        return config_mod.redacted_argv(
            self.cfg, self.cfg.get("root_path", ""),
            self.files_socket, self.files_prefix, self.access_log)


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "dufsplus/" + APP_VERSION
    sys_version = ""

    # 默认实现会把每个请求打到 stderr，这里关掉，日志由 dufs 自己记。
    def log_message(self, fmt, *args):
        return

    @property
    def ctx(self):
        return self.server.ctx

    # ------------------------------------------------------------ 方法分派

    def do_GET(self):
        self._dispatch()

    def do_HEAD(self):
        self._dispatch()

    def do_POST(self):
        self._dispatch()

    def do_PUT(self):
        self._dispatch()

    def do_PATCH(self):
        self._dispatch()

    def do_DELETE(self):
        self._dispatch()

    def do_OPTIONS(self):
        self._dispatch()

    # WebDAV：dufs 支持 MKCOL / MOVE / COPY / PROPFIND，必须原样转过去。
    def do_PROPFIND(self):
        self._dispatch()

    def do_MKCOL(self):
        self._dispatch()

    def do_MOVE(self):
        self._dispatch()

    def do_COPY(self):
        self._dispatch()

    def do_LOCK(self):
        self._dispatch()

    def do_UNLOCK(self):
        self._dispatch()

    def _dispatch(self):
        path, _, query = self.path.partition("?")
        prefix = self.ctx.prefix

        if not path.startswith(prefix):
            return self._send_json(404, {"ok": False, "error": "未知路径"})
        rest = path[len(prefix):]

        # 设置页也可以挂在 <prefix>/admin 上，和文件页共用同一个 socket。
        if rest == "/admin" or rest.startswith("/admin/"):
            rest = rest[len("/admin"):]
        if not rest:
            rest = "/"

        if rest in ("/", "/index.html"):
            return self._serve_ui()
        if rest == "/files" or rest.startswith("/files/"):
            return self._proxy()
        if rest.startswith("/api/"):
            return self._api(rest[len("/api/"):], query, path)
        if rest == "/favicon.ico":
            self.send_response_only(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        return self._send_json(404, {"ok": False, "error": "未知路径"})

    # ------------------------------------------------------------ 静态页

    def _serve_ui(self):
        try:
            with open(self.ctx.ui_path, "rb") as f:
                body = f.read()
        except OSError:
            return self._send_json(500, {"ok": False, "error": "设置页文件缺失"})
        self.send_response_only(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    # ------------------------------------------------------------ 小工具

    def _send_json(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response_only(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_html(self, code, html):
        body = html.encode("utf-8")
        self.send_response_only(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _read_json(self, limit=1 << 20):
        raw_len = self.headers.get("Content-Length")
        if not raw_len:
            raise ValueError("缺少请求体")
        try:
            length = int(raw_len)
        except ValueError:
            raise ValueError("Content-Length 不合法")
        if length <= 0 or length > limit:
            raise ValueError("请求体长度不合法")
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def _identity(self):
        uid = self.headers.get("X-Trim-Userid") or ""
        name = self.headers.get("X-Trim-Username") or ""
        return {
            "uid": uid,
            "username": name,
            "is_admin": (self.headers.get("X-Trim-Isadmin") or "").lower() == "true",
            "via_gateway": bool(uid or name),
        }

    def _require_admin(self):
        """写操作的唯一闸门。

        网关只负责"你登录了吗"，改配置和启停必须只让管理员做。
        没有网关身份头的直连请求一律拒绝，堵住最省事的那条绕过路径。
        """
        if not self._identity()["is_admin"]:
            self._send_json(403, {"ok": False, "error": "仅管理员可以修改配置或控制服务"})
            return False
        return True

    # ------------------------------------------------------------ API

    def _api(self, endpoint, query, full_path):
        ctx = self.ctx
        params = urllib.parse.parse_qs(query or "")

        if endpoint == "state":
            if self.command not in ("GET", "HEAD"):
                return self._send_json(405, {"ok": False, "error": "只支持 GET"})
            return self._handle_state()

        if endpoint == "config":
            if self.command in ("GET", "HEAD"):
                return self._send_json(200, ctx.cfg)
            if self.command in ("PUT", "POST"):
                return self._handle_save_config()
            return self._send_json(405, {"ok": False, "error": "只支持 GET/PUT"})

        if endpoint == "action":
            if self.command != "POST":
                return self._send_json(405, {"ok": False, "error": "只支持 POST"})
            return self._handle_action()

        if endpoint == "logs":
            if self.command not in ("GET", "HEAD"):
                return self._send_json(405, {"ok": False, "error": "只支持 GET"})
            return self._handle_logs(params)

        if endpoint == "browse":
            if self.command not in ("GET", "HEAD"):
                return self._send_json(405, {"ok": False, "error": "只支持 GET"})
            return self._handle_browse(params)

        return self._send_json(404, {"ok": False, "error": "未知接口"})

    def _handle_state(self):
        ctx = self.ctx
        st = ctx.supervisor.status(ctx.display_argv())
        payload = {
            "app": {
                "name": APP_NAME,
                "version": APP_VERSION,
                "dufs_version": ctx.dufs_version,
                "prefix": ctx.prefix,
                "files_url": ctx.prefix + "/files/",
                "appdest": ctx.app_dest,
                "uptime_sec": int(time.time() - ctx.started_at),
            },
            "dufs": st,
            "config": ctx.cfg,
            "identity": self._identity(),
            "warnings": _warnings(ctx, st),
        }
        self._send_json(200, payload)

    def _handle_save_config(self):
        if not self._require_admin():
            return
        ctx = self.ctx
        try:
            incoming = self._read_json()
        except (ValueError, json.JSONDecodeError) as exc:
            return self._send_json(400, {"ok": False, "error": "配置格式错误：%s" % exc})
        if not isinstance(incoming, dict):
            return self._send_json(400, {"ok": False, "error": "配置必须是对象"})

        merged = dict(ctx.cfg)
        for key in merged:
            if key in incoming:
                merged[key] = incoming[key]
        try:
            config_mod.normalize(merged)
        except config_mod.ConfigError as exc:
            return self._send_json(400, {"ok": False, "error": str(exc)})

        root_now = (merged.get("root_path") or "").strip()
        if root_now and os.path.isdir(root_now) and not os.access(root_now, os.R_OK | os.X_OK):
            return self._send_json(400, {
                "ok": False,
                "error": "应用用户读不到该目录：请先到「应用设置 → 授权目录」授权 %s，再保存" % root_now,
            })

        try:
            config_mod.save(merged, ctx.cfg_path)
        except OSError as exc:
            return self._send_json(500, {"ok": False, "error": "保存配置失败：%s" % exc})
        ctx.cfg = merged

        # 让 dufs 用新参数重跑；用户主动停过就保持停止，不擅自改变他的决定。
        argv = ctx.dufs_argv(merged)
        op_error, action = "", "left-stopped"
        try:
            if ctx.supervisor.running():
                ctx.supervisor.restart(merged, merged.get("root_path", ""), argv)
                action = "restarted"
            elif not ctx.supervisor.stopped_by_user():
                ctx.supervisor.start(merged, merged.get("root_path", ""), argv)
                action = "started"
        except (RuntimeError, OSError) as exc:
            op_error = str(exc)

        self._send_json(200, {
            "ok": op_error == "",
            "restart_error": op_error,
            "action": action,
            "config": merged,
        })

    def _handle_action(self):
        if not self._require_admin():
            return
        ctx = self.ctx
        try:
            body = self._read_json(limit=4096)
        except (ValueError, json.JSONDecodeError):
            return self._send_json(400, {"ok": False, "error": "请求格式错误"})

        action = (body or {}).get("action")
        cfg = ctx.cfg
        root = cfg.get("root_path", "")
        argv = ctx.dufs_argv(cfg)
        try:
            if action == "start":
                ctx.supervisor.start(cfg, root, argv)
            elif action == "stop":
                ctx.supervisor.stop_by_user()
            elif action == "restart":
                ctx.supervisor.restart(cfg, root, argv)
            else:
                return self._send_json(400, {"ok": False, "error": "未知操作：%s" % action})
        except (RuntimeError, OSError) as exc:
            return self._send_json(200, {"ok": False, "error": str(exc)})
        self._send_json(200, {"ok": True})

    def _handle_logs(self, params):
        # 访问日志里有客户端 IP 和访问过的文件名，只给管理员看。
        if not self._identity()["is_admin"]:
            return self._send_json(403, {"ok": False, "error": "日志仅管理员可见"})
        ctx = self.ctx
        try:
            lines = int((params.get("lines") or ["200"])[0])
        except ValueError:
            lines = 200
        lines = max(1, min(lines, 2000))
        kind = (params.get("kind") or ["access"])[0]
        path = ctx.error_log if kind == "err" else ctx.access_log

        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
        except OSError:
            return self._send_json(200, {"ok": False, "text": "", "error": "还没有日志"})

        tail = content.rstrip("\n").splitlines()[-lines:]
        self._send_json(200, {"ok": True, "text": "\n".join(tail), "path": path})

    def _handle_browse(self, params):
        # 每次浏览前刷新：用户可能在别的标签页刚改过授权目录。
        self.ctx.refresh_browser()
        raw = (params.get("path") or [""])[0]
        try:
            listing = self.ctx.browser.listing(raw)
        except BrowseError as exc:
            return self._send_json(200, {
                "ok": False,
                "error": str(exc),
                "roots": self.ctx.browser.roots(),
            })
        self._send_json(200, {"ok": True, "listing": listing})

    # ------------------------------------------------------------ 反代

    def _body_stream(self):
        """把请求体按客户端给的框架方式读出来，返回 (模式, 生成器)。"""
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in te:
            return "chunked", self._iter_chunked()
        raw_len = self.headers.get("Content-Length")
        if raw_len:
            try:
                remaining = int(raw_len)
            except ValueError:
                remaining = 0
            return "length", self._iter_length(remaining)
        return "none", iter(())

    def _iter_length(self, remaining):
        while remaining > 0:
            chunk = self.rfile.read(min(65536, remaining))
            if not chunk:
                return
            remaining -= len(chunk)
            yield chunk

    def _iter_chunked(self):
        while True:
            line = self.rfile.readline(65536)
            if not line:
                return
            try:
                size = int(line.split(b";", 1)[0].strip(), 16)
            except ValueError:
                return
            if size == 0:
                # 吞掉 trailer，直到空行
                while True:
                    trailer = self.rfile.readline(65536)
                    if trailer in (b"\r\n", b"\n", b""):
                        return
            data = self.rfile.read(size)
            if not data:
                return
            yield data
            self.rfile.read(2)  # 尾部 CRLF

    def _proxy(self):
        ctx = self.ctx
        mode, body = self._body_stream()
        upstream = dufs_mod.UnixHTTPConnection(ctx.files_socket, timeout=300)
        try:
            upstream.putrequest(self.command, self.path,
                                skip_host=True, skip_accept_encoding=True)
            for name, value in self.headers.items():
                low = name.lower()
                if low in HOP_BY_HOP or low.startswith("x-trim-"):
                    continue
                if low in ("content-length", "transfer-encoding"):
                    continue
                upstream.putheader(name, value)
            if mode == "length":
                upstream.putheader("Content-Length", self.headers.get("Content-Length"))
            elif mode == "chunked":
                upstream.putheader("Transfer-Encoding", "chunked")
            upstream.putheader("Connection", "close")
            upstream.endheaders()

            if mode == "length":
                for chunk in body:
                    upstream.send(chunk)
            elif mode == "chunked":
                for chunk in body:
                    upstream.send(b"%x\r\n" % len(chunk) + chunk + b"\r\n")
                upstream.send(b"0\r\n\r\n")

            self._relay(upstream.getresponse())
        except (OSError, http.client.HTTPException) as exc:
            self._proxy_error(exc)
        finally:
            upstream.close()

    def _relay(self, resp):
        status = resp.status
        chunked = "chunked" in (resp.getheader("Transfer-Encoding") or "").lower()
        length = resp.getheader("Content-Length")
        no_body = self.command == "HEAD" or status in (204, 304)

        self.send_response_only(status)
        for name, value in resp.getheaders():
            low = name.lower()
            if low in HOP_BY_HOP or low in ("content-length", "transfer-encoding"):
                continue
            self.send_header(name, value)
        if chunked:
            self.send_header("Transfer-Encoding", "chunked")
        elif length is not None:
            self.send_header("Content-Length", length)
        else:
            self.send_header("Connection", "close")
            self.close_connection = True
        self.end_headers()

        if no_body:
            return

        try:
            if chunked:
                while True:
                    data = resp.read(65536)
                    if not data:
                        break
                    self.wfile.write(b"%x\r\n" % len(data) + data + b"\r\n")
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            elif length is not None:
                remaining = int(length)
                while remaining > 0:
                    data = resp.read(min(65536, remaining))
                    if not data:
                        break
                    remaining -= len(data)
                    self.wfile.write(data)
                    self.wfile.flush()
            else:
                while True:
                    data = resp.read(65536)
                    if not data:
                        break
                    self.wfile.write(data)
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def _proxy_error(self, exc):
        """dufs 没起来时给一个能点回设置页的页面，而不是裸 502。"""
        prefix = self.ctx.prefix
        detail = _escape(str(exc))
        self._send_html(503, """<!doctype html><meta charset="utf-8">
<title>DUFS 未运行</title>
<style>body{font:15px/1.7 system-ui,-apple-system,"PingFang SC",sans-serif;margin:0;display:grid;place-items:center;min-height:100vh;background:#f6f8fb;color:#1f2937}
.box{max-width:520px;padding:28px 32px;background:#fff;border-radius:14px;box-shadow:0 6px 24px rgba(15,23,42,.08)}
h1{font-size:19px;margin:0 0 10px}p{margin:6px 0;color:#4b5563}
a{color:#2563eb;text-decoration:none}code{background:#f1f5f9;padding:1px 6px;border-radius:5px;font-size:13px}</style>
<div class="box"><h1>DUFS 服务未运行</h1>
<p>文件服务当前没有启动，管理界面仍然可用。</p>
<p>请到 <a href="%s/">DUFS Plus 设置</a> 查看原因并启动。</p>
<p><code>%s</code></p></div>""" % (prefix, detail))

    # HEAD 依赖 Content-Length 正确；这里没有额外处理，靠上面各分支保证。


class ThreadingUnixHTTPServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, ctx):
        self.ctx = ctx
        socketserver.UnixStreamServer.__init__(self, address, handler)


def _warnings(ctx, st):
    """把"看起来能跑、其实用户会踩坑"的配置显式说出来。"""
    cfg = ctx.cfg
    out = []
    root = (cfg.get("root_path") or "").strip()
    if not root:
        return ["尚未选择服务目录。请先到「应用设置 → 授权目录」授权一个目录，再回到本页点「浏览…」选中它。"]
    if not os.path.exists(root):
        out.append("服务目录不可访问：%s。请回到设置页确认路径。" % root)
    else:
        try:
            ctx.browser.resolve(root)
        except BrowseError as exc:
            out.append("服务目录不在已授权范围内，包用户很可能读不到它：%s" % exc)
    if not st.get("running"):
        out.append("dufs 当前未运行。")
    if cfg.get("auth_enabled") and not cfg.get("auth_rules") and not cfg.get("auth_password"):
        out.append("已开启鉴权但口令为空，dufs 会拒绝启动。")
    if cfg.get("allow_symlink"):
        out.append("已允许符号链接，dufs 可以跟随链接访问根目录之外的文件。")
    return out


def _escape(text):
    return (text.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))
