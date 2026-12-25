"""实时屏幕监控：后台每秒截屏 + 网格指纹 + 变化检测。

设计（针对“每秒识别一次、随时查看、随机应变”）：
  * 采集线程：每秒截屏一次，切网格，算每格感知哈希（0.003s），
    与上一帧比较得到“变化格子”。整帧只保留指针，不阻塞。
  * OCR 线程：低频（默认每 3 秒或按需触发），结果缓存；
    因为 OCR 要 0.85s，不能放进每秒循环，否则达不到 1Hz。
  * 查询接口（随时调用，毫秒级）：
      - status()        监控器状态、帧率、最新帧信息
      - frame()         最新帧：网格参数 + 每格指纹 + 变化格 + 截图路径
      - cell(r,c)/cell_id()  某个格子的指纹、是否变化、OCR 文字
      - changed()       最近一次变化的格子列表
      - ocr()           最新 OCR 文字（缓存）
      - watch_cell()    轮询某格直到变化（用于等待游戏响应）

视图：所有指纹都是“内容签名”，相同图标/相同画面 -> 相同签名，
因此可以用签名把图标聚类、识别棋盘，而不依赖视觉模型逐次读图。
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from PIL import Image

from ..config import settings, SNAPSHOT_DIR
from .screen import Screen, Grid

import json as _json
STATE_FILE = SNAPSHOT_DIR.parent / "logs" / "live_state.json"


def dhash(tile: Image.Image, size: int = 8) -> str:
    """差值哈希：相同内容 -> 相同字符串。对缩放/轻微位移鲁棒。"""
    g = tile.convert("L").resize((size, size + 1), Image.Resampling.LANCZOS)
    p = list(g.getdata())
    bits = []
    for r in range(size):
        for c in range(size):
            bits.append("1" if p[r * (size + 1) + c] > p[r * (size + 1) + c + 1] else "0")
    return "".join(bits)


def hamming(a: str, b: str) -> int:
    return sum(x != y for x, y in zip(a, b))


def cell_signatures(img: Image.Image, grid: Grid, size: int = 4) -> list[str]:
    """整图一次性降采样 + 4 级量化，得到每格 4x4 内容签名（十六进制）。

    比逐格 crop + LANCZOS dhash 快 ~15 倍（36,322 格：~28ms vs ~419ms），
    相同图标/相同画面 -> 相同签名；对压缩噪声鲁棒（量化到 4 级）。
    """
    W, H = grid.cols * size, grid.rows * size
    small = img.convert("L").resize((W, H), Image.Resampling.BILINEAR)
    # 4 级量化（0..3），把 JPEG/渲染噪声折叠掉
    data = small.point(lambda v: v >> 6).tobytes()
    out: list[str] = []
    step = W
    row_len = size
    for r in range(grid.rows):
        base = r * size * step
        for c in range(grid.cols):
            x = c * size
            # 直接拼接 4 行（每行 size 字节）→ hex 签名
            b = bytearray()
            for k in range(size):
                off = base + k * step + x
                b.extend(data[off:off + row_len])
            out.append(b.hex())
    return out


@dataclass
class LiveFrame:
    ts: float
    path: str
    width: int
    height: int
    grid_info: dict
    hashes: list[str]           # 长度 rows*cols，展平
    changed: list[tuple[int, int]] = field(default_factory=list)

    def cell_hash(self, r: int, c: int) -> str:
        return self.hashes[r * self.grid_info["cols"] + c]


class LiveMonitor:
    def __init__(self, interval: float | None = None, ocr_interval: float | None = None,
                 rows: int | None = None, cols: int | None = None,
                 cell_mm: float | None = None):
        self.interval = settings.live_interval if interval is None else interval
        self.ocr_interval = settings.live_ocr_interval if ocr_interval is None else ocr_interval
        self.screen = Screen(rows, cols, cell_mm)
        self._running = False
        self._thread: threading.Thread | None = None
        self._ocr_thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._frame: LiveFrame | None = None
        self._prev_hashes: list[str] | None = None
        self._ocr_text: str = ""
        self._ocr_words: list[dict] = []
        self._ocr_ts: float = 0.0
        self._fps: float = 0.0
        self._frame_times: list[float] = []
        self._last_capture: float = 0.0
        self._error: str = ""
        self._snapshot_count = 0

    # ---------- 生命周期 ----------
    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
            self._stop.clear()
        self._thread = threading.Thread(target=self._capture_loop, daemon=True, name="live-capture")
        self._thread.start()
        self._ocr_thread = threading.Thread(target=self._ocr_loop, daemon=True, name="live-ocr")
        self._ocr_thread.start()

    def stop(self) -> None:
        with self._lock:
            if not self._running:
                return
            self._running = False
            self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        if self._ocr_thread:
            self._ocr_thread.join(timeout=2)

    # ---------- 采集循环 ----------
    def _capture_once(self) -> LiveFrame | None:
        try:
            img = self.screen._capture_spectacle()
            w, h = img.size
            settings.width, settings.height = w, h
            grid = Grid.from_screen(w, h, self.screen.rows, self.screen.cols, self.screen.cell_mm)
            hashes = cell_signatures(img, grid, settings.live_signature_size)
            changed = []
            if self._prev_hashes is not None and len(self._prev_hashes) == len(hashes):
                for i, (a, b) in enumerate(zip(self._prev_hashes, hashes)):
                    if a != b:
                        changed.append((i // grid.cols, i % grid.cols))
            self._prev_hashes = hashes
            # 保存截图：用 JPEG 快速落盘（比 PNG 快很多），供随时查看
            self._snapshot_count += 1
            sid = f"live_{int(time.time()*1000)}"
            path = SNAPSHOT_DIR / f"{sid}.jpg"
            img.save(path, format="JPEG", quality=82)
            self._prune_snapshots()
            frame = LiveFrame(
                ts=time.time(), path=str(path), width=w, height=h,
                grid_info=grid.info(), hashes=hashes, changed=changed,
            )
            return frame
        except Exception as e:
            self._error = str(e)
            return None

    def _capture_loop(self) -> None:
        while not self._stop.is_set():
            t0 = time.time()
            frame = self._capture_once()
            dt = time.time() - t0
            if frame:
                with self._lock:
                    self._frame = frame
                    self._frame_times.append(frame.ts)
                    if len(self._frame_times) > 10:
                        self._frame_times.pop(0)
                    span = (self._frame_times[-1] - self._frame_times[0]
                            if len(self._frame_times) > 1 else 0.0)
                    self._fps = ((len(self._frame_times) - 1) / span) if span > 0 else 1.0 / max(dt, 0.001)
                    self._last_capture = frame.ts
                    self._error = ""
                self._write_state()
            # 保证约 interval 周期，扣除采集耗时
            self._stop.wait(max(0.01, self.interval - dt))

    def _write_state(self) -> None:
        """把最新帧状态写到文件，供独立进程的 CLI 命令读取。"""
        try:
            with self._lock:
                f = self._frame
                if not f:
                    return
                state = {
                    "ts": f.ts, "path": f.path, "size": [f.width, f.height],
                    "grid": f.grid_info, "hashes": f.hashes,
                    "changed": [[r, c] for r, c in f.changed],
                    "fps": self._fps, "frames": self._snapshot_count,
                    "ocr_text": self._ocr_text, "ocr_words": self._ocr_words,
                    "ocr_ts": self._ocr_ts, "error": self._error,
                }
            STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = STATE_FILE.with_suffix(".tmp")
            tmp.write_text(_json.dumps(state, ensure_ascii=False), encoding="utf-8")
            tmp.replace(STATE_FILE)
        except Exception:
            pass

    def _ocr_loop(self) -> None:
        while not self._stop.is_set():
            with self._lock:
                frame = self._frame
                need = (frame is not None and
                        (not self._ocr_text or time.time() - self._ocr_ts >= self.ocr_interval))
            if need and frame:
                try:
                    img = Image.open(frame.path).convert("RGB")
                    words = self.screen.ocr_words(img)
                    with self._lock:
                        self._ocr_words = [w.to_dict() for w in words]
                        self._ocr_text = "\n".join(w.text for w in words)
                        self._ocr_ts = time.time()
                    self._write_state()
                except Exception:
                    pass
            self._stop.wait(0.5)

    def _prune_snapshots(self, keep: int = 60) -> None:
        try:
            files = sorted(SNAPSHOT_DIR.glob("live_*.jpg"), key=lambda p: p.stat().st_mtime)
            for p in files[:-keep]:
                p.unlink(missing_ok=True)
        except Exception:
            pass

    # ---------- 查询接口 ----------
    def status(self) -> dict:
        with self._lock:
            f = self._frame
            return {
                "running": self._running,
                "interval": self.interval,
                "fps": round(self._fps, 2),
                "last_capture": self._last_capture,
                "frames": self._snapshot_count,
                "error": self._error,
                "ocr_age": round(time.time() - self._ocr_ts, 2) if self._ocr_ts else None,
                "latest": (f.ts if f else None),
            }

    def frame(self, include_hashes: bool = False) -> dict:
        with self._lock:
            f = self._frame
            if not f:
                return {"ok": False, "error": "监控器尚未捕获帧（可能未启动）"}
            d = {
                "ok": True, "ts": f.ts, "path": f.path,
                "size": [f.width, f.height], "grid": f.grid_info,
                "changed": [{"r": r, "c": c} for r, c in f.changed],
                "changed_count": len(f.changed),
                "ocr_text": self._ocr_text,
                "ocr_age": round(time.time() - self._ocr_ts, 2) if self._ocr_ts else None,
            }
            if include_hashes:
                d["hashes"] = f.hashes
            return d

    def cell(self, r: int, c: int) -> dict:
        with self._lock:
            f = self._frame
            if not f:
                return {"ok": False, "error": "无帧"}
            cols = f.grid_info["cols"]
            if not (0 <= r < f.grid_info["rows"] and 0 <= c < cols):
                return {"ok": False, "error": "坐标越界"}
            h = f.cell_hash(r, c)
            # 该格的 OCR 文字：用词中心落在此格判断
            words = [w for w in self._ocr_words
                     if (w["x1"] + w["x2"]) // 2 // max(1, f.width // cols) == c
                     and (w["y1"] + w["y2"]) // 2 // max(1, f.height // f.grid_info["rows"]) == r]
            return {
                "ok": True, "r": r, "c": c, "hash": h,
                "changed": (r, c) in f.changed,
                "text": " ".join(w["text"] for w in words),
                "words": words,
            }

    def changed(self) -> dict:
        with self._lock:
            f = self._frame
            if not f:
                return {"ok": False, "error": "无帧"}
            cols = f.grid_info["cols"]
            return {
                "ok": True, "ts": f.ts, "count": len(f.changed),
                "cells": [{"r": r, "c": c, "hash": f.cell_hash(r, c)} for r, c in f.changed],
            }

    def cell_map(self, r1: int = 0, c1: int = 0, r2: int | None = None,
                 c2: int | None = None) -> dict:
        """返回区域内每格的签名矩阵（用于图标聚类/棋盘识别）。"""
        with self._lock:
            f = self._frame
            if not f:
                return {"ok": False, "error": "无帧"}
            rows, cols = f.grid_info["rows"], f.grid_info["cols"]
            r2 = rows - 1 if r2 is None else min(r2, rows - 1)
            c2 = cols - 1 if c2 is None else min(c2, cols - 1)
            grid = [[f.cell_hash(r, c) for c in range(c1, c2 + 1)] for r in range(r1, r2 + 1)]
            return {
                "ok": True, "rows": r2 - r1 + 1, "cols": c2 - c1 + 1,
                "origin": [r1, c1], "hashes": grid,
                "changed": [[1 if (r, c) in f.changed else 0 for c in range(c1, c2 + 1)]
                            for r in range(r1, r2 + 1)],
            }

    def wait_change(self, r: int, c: int, timeout: float = 5.0,
                    poll: float = 0.05) -> dict:
        """等待指定格子发生变化（例如点击后等游戏响应）。"""
        deadline = time.time() + timeout
        with self._lock:
            f = self._frame
            base = f.cell_hash(r, c) if f else ""
        while time.time() < deadline:
            with self._lock:
                f = self._frame
                if f and f.cell_hash(r, c) != base:
                    return {"ok": True, "changed": True, "r": r, "c": c,
                            "from": base, "to": f.cell_hash(r, c)}
            self._stop.wait(poll)
        return {"ok": True, "changed": False, "r": r, "c": c, "timeout": timeout}


live = LiveMonitor()


# ---------- 跨进程静态读取（供独立 CLI 命令使用）----------
def read_state() -> dict:
    """从状态文件读取最新监控状态（无需本进程运行监控线程）。"""
    if not STATE_FILE.exists():
        return {"ok": False, "error": "实时监控未运行（找不到状态文件）"}
    try:
        s = _json.loads(STATE_FILE.read_text(encoding="utf-8"))
        s["ok"] = True
        s["age"] = round(time.time() - s.get("ts", 0), 2)
        return s
    except Exception as e:
        return {"ok": False, "error": f"读取状态失败: {e}"}


def state_cell(r: int, c: int) -> dict:
    s = read_state()
    if not s.get("ok"):
        return s
    g = s["grid"]; cols = g["cols"]
    if not (0 <= r < g["rows"] and 0 <= c < cols):
        return {"ok": False, "error": "坐标越界"}
    h = s["hashes"][r * cols + c]
    words = [w for w in s.get("ocr_words", [])
             if (w["x1"] + w["x2"]) // 2 // max(1, s["size"][0] // cols) == c
             and (w["y1"] + w["y2"]) // 2 // max(1, s["size"][1] // g["rows"]) == r]
    return {"ok": True, "r": r, "c": c, "hash": h,
            "changed": [r, c] in s.get("changed", []),
            "text": " ".join(w["text"] for w in words), "words": words}


def state_cells(r1: int, c1: int, r2: int | None, c2: int | None) -> dict:
    s = read_state()
    if not s.get("ok"):
        return s
    g = s["grid"]
    r2 = g["rows"] - 1 if r2 is None else min(r2, g["rows"] - 1)
    c2 = g["cols"] - 1 if c2 is None else min(c2, g["cols"] - 1)
    cols = g["cols"]
    hashes = [[s["hashes"][r * cols + c] for c in range(c1, c2 + 1)] for r in range(r1, r2 + 1)]
    changed_set = {tuple(x) for x in s.get("changed", [])}
    changed = [[1 if (r, c) in changed_set else 0 for c in range(c1, c2 + 1)]
               for r in range(r1, r2 + 1)]
    return {"ok": True, "rows": r2 - r1 + 1, "cols": c2 - c1 + 1,
            "origin": [r1, c1], "hashes": hashes, "changed": changed}
