"""本机 HTTP API（仅 127.0.0.1，带令牌认证）。

用标准库 http.server 实现，无第三方依赖。
端点：
  GET  /health              健康检查（无需令牌）
  POST /command             执行单条指令 {op,...}
  POST /batch               执行多条 {steps:[...]}
  GET  /frame               当前帧摘要（文字+区块）
  GET  /frame/image         当前帧原始截图 PNG
  GET  /frame/grid          当前帧带网格标注的 PNG（安卓布局边界风格）
  GET  /history?limit=&action=
  GET  /search?q=

认证：Header  X-ScreenCtl-Token: <token>
安全：只监听 127.0.0.1；令牌错误返回 401；拒绝非本地 Host 头。
"""
from __future__ import annotations

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

from ..config import settings, LOG_DIR
from .commands import dispatcher

ENDPOINT_FILE = LOG_DIR / "server.json"
PORT_FILE = LOG_DIR / "server.port"


class Handler(BaseHTTPRequestHandler):
    server_version = "screenctl/0.1"

    def log_message(self, fmt, *args):
        # 精简日志，避免刷屏
        pass

    # ---- 工具 ----
    def _auth_ok(self) -> bool:
        return self.headers.get("X-ScreenCtl-Token") == settings.api_token

    def _send(self, code: int, payload, content_type="application/json; charset=utf-8"):
        if isinstance(payload, (dict, list)):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        elif isinstance(payload, bytes):
            body = payload
        else:
            body = str(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b"{}"
        return json.loads(raw or b"{}")

    def _local_host(self) -> bool:
        host = self.headers.get("Host", "")
        hostname = host.split(":")[0].lower()
        return hostname in ("127.0.0.1", "localhost", "::1")

    def do_GET(self):
        u = urlparse(self.path)
        path = u.path
        q = parse_qs(u.query)

        if path == "/health":
            return self._send(200, {"ok": True, "service": "screenctl", "version": "0.2.0",
                                    "pid": os.getpid()})

        if not self._local_host():
            return self._send(403, {"ok": False, "error": "仅允许本机访问"})
        if not self._auth_ok():
            return self._send(401, {"ok": False, "error": "令牌无效"})

        if path == "/frame":
            try:
                return self._send(200, {"ok": True, "data": dispatcher.agent.describe()})
            except Exception as e:
                return self._send(200, {"ok": False, "error": str(e)})

        if path in ("/frame/image", "/frame/grid"):
            try:
                from pathlib import Path
                f = dispatcher.agent._ensure_frame(settings.frame_max_age)
                ctype = "image/jpeg" if f.path.lower().endswith((".jpg", ".jpeg")) else "image/png"
                if path.endswith("grid"):
                    from PIL import Image
                    img = Image.open(f.path).convert("RGB")
                    gimg = dispatcher.agent.screen.overlay_grid(
                        img, f.grid, text_cells=f.text_cells())
                    tmp = Path(f.path).with_name(f.snapshot_id + "_grid.png")
                    gimg.save(tmp)
                    data = tmp.read_bytes()
                    ctype = "image/png"
                else:
                    data = Path(f.path).read_bytes()
                return self._send(200, data, ctype)
            except Exception as e:
                return self._send(200, {"ok": False, "error": str(e)})

        if path == "/history":
            limit = int(q.get("limit", ["50"])[0])
            action = q.get("action", [None])[0]
            rows = dispatcher.execute({"op": "history", "limit": limit, "action": action})
            return self._send(200, rows.to_dict())

        if path == "/search":
            text = q.get("q", [""])[0]
            rows = dispatcher.execute({"op": "search", "text": text})
            return self._send(200, rows.to_dict())

        return self._send(404, {"ok": False, "error": "未知路径"})

    def do_POST(self):
        u = urlparse(self.path)
        if not self._local_host():
            return self._send(403, {"ok": False, "error": "仅允许本机访问"})
        if not self._auth_ok():
            return self._send(401, {"ok": False, "error": "令牌无效"})
        try:
            body = self._read_json()
        except Exception as e:
            return self._send(400, {"ok": False, "error": f"无效 JSON: {e}"})

        if u.path == "/command":
            r = dispatcher.execute(body)
            return self._send(200, r.to_dict())
        if u.path == "/batch":
            steps = body.get("steps", [])
            r = dispatcher.execute({"op": "batch", "steps": steps,
                                    "stop_on_error": body.get("stop_on_error", True)})
            return self._send(200, r.to_dict())
        return self._send(404, {"ok": False, "error": "未知路径"})


def write_endpoint(port: int, token: str) -> None:
    """写入本机服务地址，供 CLI 与极速 sc 客户端自动转发（原子替换）。"""
    try:
        ENDPOINT_FILE.parent.mkdir(parents=True, exist_ok=True)
        PORT_FILE.write_text(str(port), encoding="utf-8")
        tmp = ENDPOINT_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps({"port": port, "token": token,
                                   "pid": os.getpid(), "ts": time.time()}),
                       encoding="utf-8")
        tmp.replace(ENDPOINT_FILE)
    except Exception:
        pass


def clear_endpoint() -> None:
    try:
        info = json.loads(ENDPOINT_FILE.read_text(encoding="utf-8"))
        if info.get("pid") == os.getpid():
            ENDPOINT_FILE.unlink(missing_ok=True)
            PORT_FILE.unlink(missing_ok=True)
    except Exception:
        pass


def start_server(host: str | None = None, port: int | None = None,
                 background: bool = False) -> ThreadingHTTPServer:
    host = host or settings.api_host
    port = port or settings.api_port
    httpd = ThreadingHTTPServer((host, port), Handler)
    write_endpoint(httpd.server_address[1], settings.api_token)
    if background:
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
    return httpd


def run_forever(host: str | None = None, port: int | None = None) -> None:
    httpd = start_server(host, port)
    addr = httpd.server_address
    print(f"screenctl API 运行中: http://{addr[0]}:{addr[1]}", flush=True)
    print(f"令牌: {settings.api_token}", flush=True)
    print("按 Ctrl+C 停止", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
        httpd.shutdown()
    finally:
        clear_endpoint()
