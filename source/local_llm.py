"""
本地翻译模型（llama.cpp）的启动/停止工具。

被两处用到：
  · app.py    —— 打开软件时自动拉起服务（配置指向本机才触发）
  · server.py —— 设置面板里点「启动本地服务」时按需拉起

进程句柄存在模块级，方便退出时统一收掉。
"""

from __future__ import annotations

import os
import socket
import subprocess
import time
import threading
from typing import Optional

_PROC: Optional[subprocess.Popen] = None
_LOCK = threading.Lock()
_WARMUP = None
_WARMUP_PORT = None
_STOPPING = threading.Event()


def port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        return s.connect_ex((host, port)) == 0


def llama_exe(base_dir: str) -> str:
    return os.path.join(base_dir, "local-llm", "llama", "llama-server.exe")


def first_model(base_dir: str) -> Optional[str]:
    """local-llm/models 里第一个 .gguf（用户换成 7B 时不用改代码）。"""
    models_dir = os.path.join(base_dir, "local-llm", "models")
    try:
        names = sorted(n for n in os.listdir(models_dir) if n.lower().endswith(".gguf"))
    except OSError:
        return None
    return os.path.join(models_dir, names[0]) if names else None


def model_by_name(base_dir: str, name: str) -> Optional[str]:
    """按文件名（可带可不带 .gguf）找模型。"""
    if not name:
        return None
    models_dir = os.path.join(base_dir, "local-llm", "models")
    for candidate in (name, name + ".gguf"):
        path = os.path.join(models_dir, candidate)
        if os.path.isfile(path):
            return path
    return None


def is_running(port: int, host: str = "127.0.0.1") -> bool:
    return port_open(host, port)


def warm_up(base_dir: str, port: int, alias: str, idle_minutes: int = 0) -> None:
    """与 WebView 启动并行加载，不阻塞书架、原文或已缓存的译文。"""
    global _WARMUP, _WARMUP_PORT
    with _LOCK:
        if _WARMUP is not None and _WARMUP.is_alive():
            return
        _STOPPING.clear()
        _WARMUP_PORT = port
        _WARMUP = threading.Thread(target=start, args=(base_dir, port, alias),
                                   kwargs={"idle_minutes": idle_minutes},
                                   name="local-model-warmup", daemon=True)
        _WARMUP.start()


def is_warming(port: int) -> bool:
    return _WARMUP_PORT == port and _WARMUP is not None and _WARMUP.is_alive()


def is_sleeping(port: int) -> bool:
    """只读本机托管进程的状态。/props 不发起推理，也不会唤醒模型。"""
    proc = _PROC
    if proc is None or proc.poll() is not None:
        return False
    import json
    import urllib.request
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}/props", timeout=.35) as r:
            props = json.load(r)
            return isinstance(props, dict) and props.get("is_sleeping") is True
    except (OSError, ValueError):
        return False


def wait_for_endpoint(base_url: str) -> None:
    """首次本机请求等待所在端口的启动任务，云端/手动管理的服务不受影响。"""
    from urllib.parse import urlparse
    worker = _WARMUP
    if worker is None or not worker.is_alive():
        return
    url = urlparse(base_url)
    if url.hostname in ("127.0.0.1", "localhost", "::1") and (url.port or 8080) == _WARMUP_PORT:
        worker.join(timeout=45)


def start(base_dir: str, port: int = 8080, alias: str = "", wait: float = 40, *,
          idle_minutes: int = 0) -> bool:
    """
    起服务并等它就绪，返回是否可用。

    已经有人在这个端口上跑（手动起的 / 上次没退干净）时直接返回 True。
    """
    host = "127.0.0.1"
    with _LOCK:
        if _STOPPING.is_set() and threading.current_thread() is _WARMUP:
            return False
        _STOPPING.clear()
        if (_PROC is None or _PROC.poll() is not None) and port_open(host, port, timeout=0.08):
            return True
        if (_PROC is None or _PROC.poll() is not None) and not _spawn(base_dir, port, alias, idle_minutes):
            return False
    return _wait(port, host, wait)


def _spawn(base_dir, port, alias, idle_minutes=0):
    global _PROC
    host = "127.0.0.1"
    exe = llama_exe(base_dir)
    model = model_by_name(base_dir, alias) or first_model(base_dir)
    if not os.path.isfile(exe) or not model:
        return False

    idle_args = ["--sleep-idle-seconds", str(idle_minutes * 60)] if idle_minutes else []
    try:
        flags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW：不要黑框
        with open(os.path.join(base_dir, "local-llm", "server.log"), "ab", buffering=0) as log:
            _PROC = subprocess.Popen(
                [exe, "-m", model, "--host", host, "--port", str(port),
                 "-ngl", "99", "-c", "8192", "-ctk", "q8_0", "-ctv", "q8_0",
                 "--alias", os.path.basename(model)[:-5],
                 # 限制批次工作区和提示缓存，保留原上下文和自动并发槽位。
                 "-b", "512", "-ub", "128", "--poll", "0", "-cram", "128", "-t", "4", *idle_args],
                cwd=os.path.dirname(exe), stdout=log, stderr=log,
                stdin=subprocess.DEVNULL, creationflags=flags,
            )
    except Exception:
        return False

    return True


def _healthy(host: str, port: int, timeout: float = 1.0) -> bool:
    """llama-server 的 /health 只有模型真加载完才返回 {"status":"ok"}。"""
    import urllib.request

    try:
        with urllib.request.urlopen(f"http://{host}:{port}/health", timeout=timeout) as r:
            return b'"ok"' in r.read(256)
    except Exception:
        return False


def _wait(port: int, host: str, timeout: float) -> bool:
    global _PROC
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _STOPPING.is_set():
            return False
        # 端口通了不代表能翻译：模型还在加载时 /v1 会回 503。
        # 所以优先等 /health 就绪，个别版本没有该路由时退回端口探测。
        if _healthy(host, port):
            return True
        if _PROC is not None and _PROC.poll() is not None:
            return False
        _STOPPING.wait(0.25)
    return port_open(host, port)


def stop() -> None:
    """关软件时收掉自己起的进程，别在后台占显存。"""
    global _PROC
    with _LOCK:
        _STOPPING.set()
        proc, _PROC = _PROC, None
    if not proc or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=6)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=2)
        except Exception:
            pass
