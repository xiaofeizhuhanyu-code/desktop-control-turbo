"""命令行入口：python -m screenctl.cli <命令> ...

Turbo：若本机常驻服务（serve）已在运行，命令自动通过 127.0.0.1 HTTP 转发给
已预热的 Agent，省去每次 ~350ms 的 Python 启动/导入开销（单命令 ~15-30ms）。
加 --local 可强制在本进程执行。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from .config import settings

PKG_PARENT = Path(__file__).resolve().parent.parent


def print_result(r, as_json=False):
    if as_json:
        print(json.dumps(r.to_dict() if hasattr(r, "to_dict") else r,
                         ensure_ascii=False, indent=2))
        return
    mark = "OK " if r.ok else "ERR"
    print(f"[{mark}] {r.action}: {r.detail}")
    if r.data is not None:
        s = json.dumps(r.data, ensure_ascii=False)
        if len(s) > 1200:
            s = s[:1200] + " ..."
        print("   ", s)


class _FwdResult:
    def __init__(self, d: dict):
        self.ok = bool(d.get("ok"))
        self.action = d.get("action", "")
        self.detail = d.get("detail", "")
        self.data = d.get("data")
        self.ts = d.get("ts", 0.0)

    def to_dict(self):
        return {"ok": self.ok, "action": self.action, "detail": self.detail,
                "data": self.data, "ts": self.ts}


def _endpoint() -> dict | None:
    from .api.server import ENDPOINT_FILE
    try:
        d = json.loads(ENDPOINT_FILE.read_text(encoding="utf-8"))
        if d.get("token") != settings.api_token:
            return None
        return d
    except Exception:
        return None


def _post(cmd: dict, port: int, timeout: float = 60.0) -> _FwdResult | None:
    import urllib.request
    url = f"http://127.0.0.1:{port}/command"
    body = json.dumps(cmd, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json",
        "X-ScreenCtl-Token": settings.api_token,
        "Host": "127.0.0.1",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return _FwdResult(json.loads(resp.read().decode("utf-8")))
    except Exception:
        return None


def _autostart_daemon() -> dict | None:
    if not settings.daemon_autostart:
        return None
    try:
        subprocess.Popen(
            [sys.executable, "-m", "screenctl.cli", "--local", "serve"],
            cwd=str(PKG_PARENT), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception:
        return None
    deadline = time.time() + 2.0
    while time.time() < deadline:
        ep = _endpoint()
        if ep and _post({"op": "describe"}, ep["port"], timeout=2.0) is not None:
            return ep
        time.sleep(0.05)
    return None


def try_forward(cmd: dict) -> _FwdResult | None:
    ep = _endpoint() or _autostart_daemon()
    if not ep:
        return None
    return _post(cmd, int(ep["port"]))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="screenctl", description="本地桌面感知与自动化工具（Turbo）")
    p.add_argument("--json", action="store_true", help="以 JSON 输出")
    p.add_argument("--local", action="store_true", help="强制本进程执行，不转发给常驻服务")
    sub = p.add_subparsers(dest="cmd")

    sub.add_parser("see", help="截屏+2mm切块+OCR")
    psee = sub.add_parser("describe", help="当前屏幕文字摘要与网格参数")
    psee.add_argument("--refresh", action="store_true", help="强制重新截屏")
    sub.add_parser("grid-info", help="网格几何参数（O(1)，不截屏）")
    sub.add_parser("grid", help="生成带网格线的截图并返回路径")
    pgr = sub.add_parser("grid-region", help="局部放大网格视图")
    pgr.add_argument("x1", type=int); pgr.add_argument("y1", type=int)
    pgr.add_argument("x2", type=int); pgr.add_argument("y2", type=int)
    pgr.add_argument("--zoom", type=int, default=4)
    sub.add_parser("windows", help="列出窗口")
    sub.add_parser("close-all", help="关闭所有普通窗口")
    sub.add_parser("history", help="操作日志")
    sub.add_parser("daemon-status", help="常驻服务状态")

    # 实时监控（守护进程方案）
    sub.add_parser("live-daemon", help="前台常驻：高速截屏+指纹+变化检测（默认 ~5Hz）")
    sub.add_parser("live-start", help="在常驻服务内启动实时监控")
    sub.add_parser("live-stop", help="停止实时监控")
    sub.add_parser("live-status", help="实时监控状态")
    plf = sub.add_parser("live-frame", help="最新帧（含变化格）")
    plf.add_argument("--hashes", action="store_true", help="包含全量格指纹")
    plc = sub.add_parser("live-cell", help="某格内容")
    plc.add_argument("r", type=int); plc.add_argument("c", type=int)
    plcs = sub.add_parser("live-cells", help="区域签名矩阵")
    plcs.add_argument("--r1", type=int, default=0); plcs.add_argument("--c1", type=int, default=0)
    plcs.add_argument("--r2", type=int); plcs.add_argument("--c2", type=int)
    sub.add_parser("live-changed", help="最近变化的格子")
    sub.add_parser("live-ocr", help="最新OCR文字（缓存）")
    plw = sub.add_parser("live-watch", help="等待某格变化")
    plw.add_argument("r", type=int); plw.add_argument("c", type=int)
    plw.add_argument("--timeout", type=float, default=5.0)

    pc = sub.add_parser("click", help="点击坐标/文字/区块")
    pc.add_argument("x", type=int, nargs="?"); pc.add_argument("y", type=int, nargs="?")
    pc.add_argument("--button", default="left")
    pc.add_argument("--text"); pc.add_argument("--cell")
    pc.add_argument("--nx", type=float); pc.add_argument("--ny", type=float)

    pt = sub.add_parser("click-text", help="按屏幕文字点击（词框精确中心）")
    pt.add_argument("text")
    pt.add_argument("--refresh", action="store_true", help="强制重新截屏 OCR")

    pb = sub.add_parser("click-cell", help="按区块 id 点击")
    pb.add_argument("cell")

    pdc = sub.add_parser("double-click", help="双击")
    pdc.add_argument("x", type=int, nargs="?"); pdc.add_argument("y", type=int, nargs="?")
    pdc.add_argument("--text"); pdc.add_argument("--cell")
    pdc.add_argument("--interval", type=float)

    prc = sub.add_parser("right-click", help="右键")
    prc.add_argument("x", type=int, nargs="?"); prc.add_argument("y", type=int, nargs="?")
    prc.add_argument("--text"); prc.add_argument("--cell")

    pl = sub.add_parser("longpress", help="长按（支持坐标/文字/区块、修饰键）")
    pl.add_argument("x", type=int, nargs="?"); pl.add_argument("y", type=int, nargs="?")
    pl.add_argument("--seconds", type=float, default=1.0)
    pl.add_argument("--button", default="left")
    pl.add_argument("--hold-keys", default="", help="按住的修饰键，如 ctrl+shift")
    pl.add_argument("--text"); pl.add_argument("--cell")

    pd = sub.add_parser("drag", help="拖拽（支持折线路径、长按后拖动、文字/区块起终点）")
    pd.add_argument("x1", type=int, nargs="?"); pd.add_argument("y1", type=int, nargs="?")
    pd.add_argument("x2", type=int, nargs="?"); pd.add_argument("y2", type=int, nargs="?")
    pd.add_argument("--duration", type=float, default=None, help="移动时长，0=极速")
    pd.add_argument("--button", default="left")
    pd.add_argument("--hold-before", type=float, default=0.0, help="按下后先保持 N 秒再拖")
    pd.add_argument("--hold-after", type=float, default=0.0)
    pd.add_argument("--hold-keys", default="", help="拖拽期间按住的修饰键")
    pd.add_argument("--path", default="", help="中间路点 JSON，如 [[400,300],[500,320]]")
    pd.add_argument("--text1"); pd.add_argument("--text2")
    pd.add_argument("--cell1"); pd.add_argument("--cell2")

    ps = sub.add_parser("swipe", help="滑动（语义同拖拽）")
    ps.add_argument("x1", type=int); ps.add_argument("y1", type=int)
    ps.add_argument("x2", type=int); ps.add_argument("y2", type=int)
    ps.add_argument("--duration", type=float, default=None)

    psc = sub.add_parser("scroll", help="滚轮")
    psc.add_argument("amount", type=int)
    psc.add_argument("x", type=int, nargs="?"); psc.add_argument("y", type=int, nargs="?")
    psc.add_argument("--text"); psc.add_argument("--cell")
    psc.add_argument("--horizontal", action="store_true")

    ph = sub.add_parser("hotkey", help="快捷键，如 ctrl+l")
    ph.add_argument("keys", help="用 + 连接，如 ctrl+shift+t")

    pk = sub.add_parser("key", help="单键")
    pk.add_argument("key")

    pty = sub.add_parser("type", help="输入 ASCII 文本")
    pty.add_argument("text")

    ppa = sub.add_parser("paste", help="粘贴文本（支持中文，无需 xclip）")
    ppa.add_argument("text")

    pach = sub.add_parser("achieve", help="复杂目标交给视觉模型")
    pach.add_argument("goal")

    pcmd = sub.add_parser("command", help="执行原始指令 JSON")
    pcmd.add_argument("json")

    pserve = sub.add_parser("serve", help="启动常驻本机 HTTP API（CLI 自动转发目标）")
    pserve.add_argument("--host", default=None)
    pserve.add_argument("--port", type=int, default=None)
    return p


def _keys(s: str) -> list[str] | None:
    return [k for k in s.replace("+", ",").split(",") if k.strip()] or None


def build_command(args, cmd: str) -> dict | None:
    """把 CLI 参数映射成统一 JSON DSL 指令（本地与转发共用）。"""
    if cmd == "see":
        return {"op": "see"}
    if cmd == "describe":
        return {"op": "describe"}
    if cmd == "grid-info":
        return {"op": "grid_info"}
    if cmd == "grid-region":
        return {"op": "grid_region", "x1": args.x1, "y1": args.y1,
                "x2": args.x2, "y2": args.y2, "zoom": args.zoom}
    if cmd == "windows":
        return {"op": "windows"}
    if cmd == "close-all":
        return {"op": "close_windows"}
    if cmd == "history":
        return {"op": "history"}
    if cmd == "live-start":
        return {"op": "live_start"}
    if cmd == "live-stop":
        return {"op": "live_stop"}
    if cmd == "live-watch":
        return {"op": "live_wait", "r": args.r, "c": args.c, "timeout": args.timeout}
    if cmd == "click":
        return {"op": "click", "x": args.x, "y": args.y, "button": args.button,
                "text": args.text, "cell": args.cell, "nx": args.nx, "ny": args.ny}
    if cmd == "click-text":
        return {"op": "click_text", "text": args.text,
                "refresh": True if args.refresh else None}
    if cmd == "click-cell":
        return {"op": "click_cell", "cell": args.cell}
    if cmd == "double-click":
        return {"op": "double_click", "x": args.x, "y": args.y,
                "text": args.text, "cell": args.cell, "interval": args.interval}
    if cmd == "right-click":
        return {"op": "right_click", "x": args.x, "y": args.y,
                "text": args.text, "cell": args.cell}
    if cmd == "longpress":
        return {"op": "long_press", "x": args.x, "y": args.y,
                "seconds": args.seconds, "button": args.button,
                "hold_keys": _keys(args.hold_keys), "text": args.text, "cell": args.cell}
    if cmd == "drag":
        path = json.loads(args.path) if args.path else None
        return {"op": "drag", "x1": args.x1, "y1": args.y1, "x2": args.x2, "y2": args.y2,
                "duration": args.duration, "button": args.button,
                "hold_before": args.hold_before, "hold_after": args.hold_after,
                "hold_keys": _keys(args.hold_keys), "path": path,
                "text1": args.text1, "text2": args.text2,
                "cell1": args.cell1, "cell2": args.cell2}
    if cmd == "swipe":
        return {"op": "swipe", "x1": args.x1, "y1": args.y1,
                "x2": args.x2, "y2": args.y2, "duration": args.duration}
    if cmd == "scroll":
        return {"op": "scroll", "amount": args.amount, "x": args.x, "y": args.y,
                "text": args.text, "cell": args.cell, "horizontal": args.horizontal}
    if cmd == "hotkey":
        return {"op": "hotkey", "keys": args.keys.split("+")}
    if cmd == "key":
        return {"op": "key", "key": args.key}
    if cmd == "type":
        return {"op": "type", "text": args.text}
    if cmd == "paste":
        return {"op": "paste", "text": args.text}
    if cmd == "achieve":
        return {"op": "achieve", "goal": args.goal}
    if cmd == "command":
        try:
            return json.loads(args.json)
        except json.JSONDecodeError as e:
            print(f"JSON 解析失败: {e}", file=sys.stderr)
            sys.exit(2)
    return None


def main(argv=None):
    args = build_parser().parse_args(argv)
    cmd = args.cmd
    if not cmd:
        build_parser().print_help()
        return 0

    if cmd == "serve":
        from .api.server import run_forever
        run_forever(args.host, args.port)
        return 0

    if cmd == "daemon-status":
        ep = _endpoint()
        from .core.models import ActionResult
        r = ActionResult(ep is not None, "daemon-status",
                         f"常驻服务运行中: 127.0.0.1:{ep['port']}" if ep else "无常驻服务",
                         ep)
        print_result(r, args.json)
        return 0

    if cmd == "live-daemon":
        from .core.live import live
        print(f"实时监控启动：{live.interval}s 周期截屏+指纹+变化检测（Ctrl+C 停止）", flush=True)
        live.start()
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            live.stop()
        return 0

    # 实时查询（跨进程读状态文件，毫秒级）
    if cmd.startswith("live-") and cmd != "live-start" and cmd != "live-stop":
        from .core.live import read_state, state_cell, state_cells
        from .core.models import ActionResult
        if cmd == "live-status":
            s = read_state()
            s.pop("hashes", None)
            r = ActionResult(s.get("ok", False), "live-status", "ok" if s.get("ok") else s.get("error", ""), s)
        elif cmd == "live-frame":
            s = read_state()
            if not getattr(args, "hashes", False):
                s.pop("hashes", None)
            r = ActionResult(s.get("ok", False), "live-frame", "ok", s)
        elif cmd == "live-cell":
            d = state_cell(args.r, args.c)
            r = ActionResult(d.get("ok", False), "live-cell", "ok", d)
        elif cmd == "live-cells":
            d = state_cells(args.r1, args.c1, args.r2, args.c2)
            r = ActionResult(d.get("ok", False), "live-cells", "ok", d)
        elif cmd == "live-changed":
            s = read_state()
            d = {"ok": s.get("ok", False), "ts": s.get("ts"),
                 "count": len(s.get("changed", [])),
                 "cells": [{"r": x[0], "c": x[1]} for x in s.get("changed", [])]}
            r = ActionResult(d["ok"], "live-changed", "ok", d)
        elif cmd == "live-ocr":
            s = read_state()
            r = ActionResult(s.get("ok", False), "live-ocr", "ok",
                             {"text": s.get("ocr_text", ""), "words": s.get("ocr_words", []),
                              "ts": s.get("ocr_ts")})
        elif cmd == "live-watch":
            from .api.commands import dispatcher
            r = dispatcher.execute({"op": "live_wait", "r": args.r, "c": args.c,
                                    "timeout": args.timeout})
        else:
            r = ActionResult(False, cmd, "未知 live 命令")
        print_result(r, args.json)
        return 0 if r.ok else 1

    payload = build_command(args, cmd)

    # 优先转发给常驻服务（预热进程，省去 Python 启动 + 导入）
    if payload is not None and not args.local and cmd != "grid":
        fwd = try_forward(payload)
        if fwd is not None:
            print_result(fwd, args.json)
            return 0 if fwd.ok else 1

    if cmd == "grid":
        from .api.commands import dispatcher
        from .core.models import ActionResult
        a = dispatcher.agent
        r = a.see()
        if r.ok:
            from PIL import Image
            f = a.frame
            img = Image.open(f.path).convert("RGB")
            gimg = a.screen.overlay_grid(img, f.grid, text_cells=f.text_cells())
            out = Path(f.path).with_name(f.snapshot_id + "_grid.png")
            gimg.save(out)
            info = f.grid.info()
            r = ActionResult(True, "grid", f"{out} ({info['rows']}x{info['cols']}格)",
                             {"path": str(out), "grid": info})
    elif payload is not None:
        from .api.commands import dispatcher
        r = dispatcher.execute(payload)
    else:
        build_parser().print_help()
        return 1

    print_result(r, args.json)
    return 0 if r.ok else 1


if __name__ == "__main__":
    sys.exit(main())
