"""dufs 子进程的监督者，以及一个走 Unix Socket 的极简 HTTP 客户端。

进程模型：本服务是 dufs 的父进程，杀自己就先停 dufs。
这样对外只有一个 pid 文件，"应用是否在运行"不会有第二套答案。
"""

import http.client
import os
import signal
import socket
import subprocess
import threading
import time


class UnixHTTPConnection(http.client.HTTPConnection):
    """http.client 默认只连 TCP；覆写 connect() 走 AF_UNIX。

    stdlib 没有现成的 unix socket 客户端，这是标准做法。
    """

    def __init__(self, socket_path, timeout=30):
        http.client.HTTPConnection.__init__(self, "localhost", timeout=timeout)
        self._socket_path = socket_path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._socket_path)
        self.sock = sock


def unix_request(socket_path, method, url, timeout=5):
    """发一个最小请求，返回 (status, headers, body)。仅用于探活与内部调用。"""
    conn = UnixHTTPConnection(socket_path, timeout=timeout)
    try:
        conn.request(method, url, headers={"Connection": "close"})
        resp = conn.getresponse()
        body = resp.read()
        return resp.status, dict(resp.getheaders()), body
    finally:
        conn.close()


class Supervisor(object):
    def __init__(self, dufs_bin, socket_path, prefix, access_log, error_log):
        self.dufs_bin = dufs_bin
        self.socket_path = socket_path
        self.prefix = prefix
        self.access_log = access_log
        self.error_log = error_log

        self._lock = threading.RLock()
        self._proc = None
        self._started_at = 0.0
        self._last_error = ""
        self._last_exit = ""
        # 区分"用户手动停的"和"配置坏了起不来"：
        # 前者保存配置时不该偷偷拉起，后者应该自动重试。
        self._stopped_by_user = False

    # ---------------------------------------------------------------- 查询

    def running(self):
        with self._lock:
            return self._running_locked()

    def _running_locked(self):
        return self._proc is not None and self._proc.poll() is None

    def status(self, argv):
        with self._lock:
            running = self._running_locked()
            data = {
                "running": running,
                "pid": self._proc.pid if running else 0,
                "last_error": self._last_error,
                "last_exit": self._last_exit,
                "socket": self.socket_path,
                "argv": argv,
                "stopped_by_user": self._stopped_by_user,
            }
            if running and self._started_at:
                data["started_at"] = time.strftime(
                    "%Y-%m-%dT%H:%M:%S", time.localtime(self._started_at))
                data["uptime_sec"] = int(time.time() - self._started_at)
            return data

    # ---------------------------------------------------------------- 启停

    def start(self, cfg, root, argv):
        """启动 dufs，并等到它真的可用（不是"进程起来了就算成功"）。"""
        with self._lock:
            if self._running_locked():
                return

            if not root:
                raise RuntimeError("尚未配置服务目录")
            if not os.path.exists(root):
                raise RuntimeError("服务目录不可访问：%s" % root)

            # 上次异常退出会留下 socket，dufs 会因为地址被占用起不来。
            _silent_unlink(self.socket_path)

            err = open(self.error_log, "ab", buffering=0) if self.error_log else subprocess.DEVNULL
            try:
                proc = subprocess.Popen(
                    [self.dufs_bin] + argv,
                    cwd=root,
                    stdout=err,
                    stderr=err,
                    preexec_fn=os.setsid,   # 独立进程组，停止时整组收割
                    close_fds=True,
                )
            except OSError as exc:
                raise RuntimeError("启动 dufs 失败：%s" % exc)

            self._proc = proc
            self._started_at = time.time()
            self._last_error = ""
            self._last_exit = ""
            self._stopped_by_user = False

        try:
            self._wait_healthy(proc, timeout=15.0)
        except RuntimeError as exc:
            detail = self.tail_error_log(3)
            self.stop()
            with self._lock:
                self._last_error = str(exc) + (("；dufs 输出：" + detail) if detail else "")
            raise

    def _wait_healthy(self, proc, timeout):
        deadline = time.time() + timeout
        url = self.prefix + "/__dufs__/health"
        while time.time() < deadline:
            if proc.poll() is not None:
                raise RuntimeError("dufs 进程启动后立即退出（退出码 %s）" % proc.returncode)
            try:
                status, _, _ = unix_request(self.socket_path, "GET", url, timeout=2)
                if status == 200:
                    _chmod_quiet(self.socket_path, 0o666)
                    return
            except (OSError, http.client.HTTPException):
                pass
            time.sleep(0.25)
        raise RuntimeError("dufs 在 15 秒内未就绪")

    def stop(self):
        with self._lock:
            proc = self._proc
            self._proc = None
            self._started_at = 0.0
        if proc is None:
            _silent_unlink(self.socket_path)
            return

        pid = proc.pid
        try:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
        except OSError:
            try:
                proc.terminate()
            except OSError:
                pass

        deadline = time.time() + 8.0
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            time.sleep(0.1)
        if proc.poll() is None:
            try:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            except OSError:
                try:
                    proc.kill()
                except OSError:
                    pass
        _silent_unlink(self.socket_path)

    def stop_by_user(self):
        self.stop()
        with self._lock:
            self._stopped_by_user = True

    def stopped_by_user(self):
        with self._lock:
            return self._stopped_by_user

    def restart(self, cfg, root, argv):
        self.stop()
        self.start(cfg, root, argv)

    def tail_error_log(self, lines):
        """读 dufs 的 stderr，把"启动失败"变成用户能看懂的一句话。"""
        try:
            with open(self.error_log, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
        except OSError:
            return ""
        tail = [ln for ln in content.strip().splitlines() if ln.strip()][-lines:]
        text = " ".join(tail).strip()
        return text[-400:] if len(text) > 400 else text


def _silent_unlink(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def _chmod_quiet(path, mode):
    try:
        os.chmod(path, mode)
    except OSError:
        pass
