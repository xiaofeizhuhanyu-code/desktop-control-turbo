"""Agent 决策层：统一编排屏幕感知、决策与动作执行。

核心策略（对应需求“简单直接识别，复杂再调视觉模型”）：
  1. 简单场景：目标能映射到 OCR 文字 / 区块 id / 明确坐标 -> 直接执行，零模型调用。
  2. 复杂场景：只有自然语言目标且 OCR 找不到 -> 交给视觉模型给出结构化动作。
  3. 所有动作 -> 操作日志（SQLite）。

Turbo 与坐标统一：
  * 帧按 settings.frame_max_age 复用，避免重复截屏+OCR。
  * 所有鼠标动作（点击/长按/拖拽/滑动/滚轮）都支持 text / cell / 绝对像素定位。
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Iterable, Sequence

from ..config import settings
from ..store.db import db
from .screen import Screen, Frame, Grid
from .input import Input
from .windows import windows, WinInfo
from .vision import vision
from .models import Coordinate, ActionResult, find_text_cell


class DesktopAgent:
    def __init__(self, rows: int | None = None, cols: int | None = None,
                 cell_mm: float | None = None):
        self.screen = Screen(rows, cols, cell_mm)
        self.input = Input()
        self.frame: Frame | None = None

    # ---------- 感知 ----------
    def see(self, with_ocr: bool = True, save: bool = True) -> ActionResult:
        """截屏并刷新当前帧（含网格与 OCR 文本）。"""
        try:
            frame = self.screen.snapshot(with_ocr=with_ocr)
            self.frame = frame
            if save:
                db.save_snapshot(frame)
            info = frame.grid.info()
            db.log("see", True, f"{frame.width}x{frame.height}, {info['rows']}x{info['cols']} cells@{info['cell_mm'][0]}mm",
                   {"snapshot": frame.snapshot_id, "grid": info, "backend": self.screen.backend})
            return ActionResult(True, "see",
                                f"捕获 {frame.width}x{frame.height}，{info['rows']}×{info['cols']}格，"
                                f"单格 {info['cell_mm'][0]}×{info['cell_mm'][1]}mm", info)
        except Exception as e:
            db.log("see", False, str(e))
            return ActionResult(False, "see", str(e))

    def _ensure_frame(self, max_age: float | None = None) -> Frame:
        if self.frame is None or (max_age is not None and
                                  time.time() - self.frame.ts > max_age):
            res = self.see()
            if not res.ok:
                raise RuntimeError(res.detail)
        assert self.frame is not None
        return self.frame

    def _grid(self) -> Grid:
        """网格几何（无需截屏；O(1) 读显示尺寸 + 缓存网格）。"""
        if self.frame is not None:
            return self.frame.grid
        from .xlib import get_x
        w, h = get_x().screen_size()
        return Grid.from_screen(w, h, self.screen.rows, self.screen.cols, self.screen.cell_mm)

    def grid_info(self) -> dict:
        return self._grid().info()

    def describe(self) -> dict:
        """返回屏幕文字摘要 + 网格参数（不返回 3.6 万个空格子）。"""
        f = self._ensure_frame(settings.frame_max_age)
        cells = [c.to_dict() for c in f.text_cells()]
        return {
            "snapshot": f.snapshot_id,
            "size": [f.width, f.height],
            "grid": f.grid.info(),
            "text": f.text,
            "text_cells": cells,
            "words": [w.to_dict() for w in f.words],
        }

    def grid_region(self, x1: int, y1: int, x2: int, y2: int,
                    zoom: int = 4, save: bool = True) -> ActionResult:
        """渲染局部放大网格视图（看清 2mm 格子与 id）。"""
        try:
            f = self._ensure_frame(settings.frame_max_age)
            from PIL import Image
            img = Image.open(f.path).convert("RGB")
            view = self.screen.grid_region(img, f.grid, x1, y1, x2, y2, zoom)
            path = None
            if save:
                path = str(Path(f.path).with_name(
                    f.snapshot_id + f"_region_{x1}_{y1}_{x2}_{y2}_z{zoom}.png"))
                view.save(path)
            db.log("grid_region", True, f"({x1},{y1})-({x2},{y2}) z{zoom}")
            return ActionResult(True, "grid_region", f"局部网格 {view.size}",
                                {"path": path, "size": list(view.size)})
        except Exception as e:
            db.log("grid_region", False, str(e))
            return ActionResult(False, "grid_region", str(e))

    # ---------- 统一坐标解析 ----------
    def point(self, x: int | None = None, y: int | None = None,
              text: str | None = None, cell: str | None = None,
              nx: float | None = None, ny: float | None = None) -> tuple[int, int]:
        """把 text / cell / 归一化 / 绝对像素统一解析成 (x, y)。

        优先级：text > cell > norm > absolute。cell 只需网格几何，无需 OCR。
        """
        if text is not None:
            f = self._ensure_frame(settings.frame_max_age)
            w = f.find_word(text)
            if w is not None:
                return w.center
            c = find_text_cell(f, text)
            if c is not None:
                return c.cx, c.cy
            raise ValueError(f"未在屏幕上找到文字: {text}")
        if cell is not None:
            g = self._grid()
            c = g.find_cell(cell)
            if c is None:
                raise ValueError(f"未找到区块: {cell}")
            return c.cx, c.cy
        if nx is not None and ny is not None:
            g = self._grid()
            return int(nx * g.width), int(ny * g.height)
        if x is None or y is None:
            raise ValueError("需要提供 (x,y) 或 text 或 cell 或 (nx,ny)")
        return int(x), int(y)

    def _resolve(self, coord: Coordinate) -> tuple[int, int]:
        f = self._ensure_frame(settings.frame_max_age) if coord.kind in ("cell", "text") else None
        if coord.kind == "cell" and f is None:
            return self.point(cell=coord.value)
        return coord.resolve(f, f.width if f else settings.width,
                                 f.height if f else settings.height)

    def click_coord(self, coord: Coordinate, button: str = "left") -> ActionResult:
        try:
            x, y = self._resolve(coord)
            self.input.click(x, y, button=button)
            detail = f"click {coord.kind} -> ({x},{y}) button={button}"
            db.log("click", True, detail, coord.to_dict())
            return ActionResult(True, "click", detail, {"x": x, "y": y})
        except Exception as e:
            db.log("click", False, str(e))
            return ActionResult(False, "click", str(e))

    # ---------- 简单动作 API ----------
    def click(self, x: int | None = None, y: int | None = None,
              button: str = "left",
              text: str | None = None, cell: str | None = None,
              nx: float | None = None, ny: float | None = None) -> ActionResult:
        try:
            px, py = self.point(x, y, text, cell, nx, ny)
            self.input.click(px, py, button=button)
            detail = f"click -> ({px},{py}) button={button}"
            db.log("click", True, detail, {"x": px, "y": py, "button": button})
            return ActionResult(True, "click", detail, {"x": px, "y": py})
        except Exception as e:
            db.log("click", False, str(e))
            return ActionResult(False, "click", str(e))

    def click_norm(self, nx: float, ny: float) -> ActionResult:
        return self.click(nx=nx, ny=ny)

    def click_cell(self, cell_id: str) -> ActionResult:
        return self.click(cell=cell_id)

    def click_text(self, text: str, refresh: bool | None = None) -> ActionResult:
        """核心便捷方法：识别屏幕文字 -> 直接点击其中心（无需视觉模型）。

        refresh=None（默认）：帧年龄 <= settings.frame_max_age 时直接复用，省去截屏+OCR。
        """
        try:
            if refresh is True or (refresh is None and
                                   (self.frame is None or
                                    time.time() - self.frame.ts > settings.frame_max_age)):
                self.see()
            f = self.frame
            w = f.find_word(text) if f else None
            source = f"词框中心({w.x1},{w.y1})-({w.x2},{w.y2})" if w else ""
            x, y = self.point(text=text)
            if not source:
                c = f.find_cell(f.cell_at(x, y).id) if f else None
                source = f"格子中心({c.id})" if c else "格子中心"
            self.input.click(x, y)
            detail = f"click_text '{text}' -> ({x},{y}) [{source}]"
            db.log("click_text", True, detail,
                   {"text": text, "x": x, "y": y, "source": source,
                    "word": w.to_dict() if w else None})
            return ActionResult(True, "click_text", detail,
                                {"x": x, "y": y, "source": source,
                                 "word": w.to_dict() if w else None})
        except Exception as e:
            db.log("click_text", False, str(e), {"text": text})
            return ActionResult(False, "click_text", str(e))

    def double_click(self, x: int | None = None, y: int | None = None,
                     interval: float | None = None,
                     text: str | None = None, cell: str | None = None) -> ActionResult:
        try:
            px, py = self.point(x, y, text, cell)
            self.input.double_click(px, py, interval=interval)
            detail = f"double_click ({px},{py})"
            db.log("double_click", True, detail)
            return ActionResult(True, "double_click", detail, {"x": px, "y": py})
        except Exception as e:
            db.log("double_click", False, str(e))
            return ActionResult(False, "double_click", str(e))

    def right_click(self, x: int | None = None, y: int | None = None,
                    text: str | None = None, cell: str | None = None) -> ActionResult:
        return self.click(x, y, button="right", text=text, cell=cell)

    def middle_click(self, x: int | None = None, y: int | None = None,
                     text: str | None = None, cell: str | None = None) -> ActionResult:
        return self.click(x, y, button="middle", text=text, cell=cell)

    def long_press(self, x: int | None = None, y: int | None = None,
                   seconds: float = 1.0, button: str = "left",
                   hold_keys: Sequence[str] | None = None,
                   text: str | None = None, cell: str | None = None) -> ActionResult:
        """长按：支持绝对坐标 / 文字 / 区块定位，以及修饰键与鼠标键。"""
        try:
            px, py = self.point(x, y, text, cell)
            self.input.long_press(px, py, seconds, button=button, hold_keys=hold_keys)
            detail = f"long_press ({px},{py}) {seconds}s button={button}"
            db.log("long_press", True, detail,
                   {"x": px, "y": py, "seconds": seconds, "button": button,
                    "text": text, "cell": cell})
            return ActionResult(True, "long_press", detail, {"x": px, "y": py})
        except Exception as e:
            db.log("long_press", False, str(e))
            return ActionResult(False, "long_press", str(e))

    def drag(self, x1: int | None = None, y1: int | None = None,
             x2: int | None = None, y2: int | None = None,
             duration: float | None = None, button: str = "left",
             hold_before: float = 0.0, hold_after: float = 0.0,
             path: Iterable[tuple[int, int]] | None = None,
             steps: int | None = None,
             hold_keys: Sequence[str] | None = None,
             text1: str | None = None, text2: str | None = None,
             cell1: str | None = None, cell2: str | None = None) -> ActionResult:
        """拖拽：支持像素/文字/区块起终点、多段路点、长按后拖动、修饰键。"""
        try:
            # 多段 path 若给的是 text/cell 描述，也支持解析
            resolved_path = None
            if path is not None:
                resolved_path = [self.point(*p) if len(p) >= 2 else self.point(cell=p[0])
                                 for p in path]
            p1 = self.point(x1, y1, text1, cell1)
            p2 = self.point(x2, y2, text2, cell2)
            self.input.drag(*p1, *p2, duration=duration, button=button,
                            hold_before=hold_before, hold_after=hold_after,
                            path=resolved_path, steps=steps, hold_keys=hold_keys)
            detail = f"drag {p1}->{p2}"
            db.log("drag", True, detail,
                   {"x1": p1[0], "y1": p1[1], "x2": p2[0], "y2": p2[1],
                    "duration": duration, "button": button,
                    "hold_before": hold_before, "hold_after": hold_after})
            return ActionResult(True, "drag", detail,
                                {"x1": p1[0], "y1": p1[1], "x2": p2[0], "y2": p2[1]})
        except Exception as e:
            db.log("drag", False, str(e))
            return ActionResult(False, "drag", str(e))

    def swipe(self, x1: int | None = None, y1: int | None = None,
              x2: int | None = None, y2: int | None = None,
              duration: float | None = None,
              text1: str | None = None, text2: str | None = None,
              cell1: str | None = None, cell2: str | None = None) -> ActionResult:
        try:
            p1 = self.point(x1, y1, text1, cell1)
            p2 = self.point(x2, y2, text2, cell2)
            self.input.swipe(*p1, *p2, duration=duration)
            detail = f"swipe {p1}->{p2}"
            db.log("swipe", True, detail)
            return ActionResult(True, "swipe", detail)
        except Exception as e:
            db.log("swipe", False, str(e))
            return ActionResult(False, "swipe", str(e))

    def scroll(self, amount: int, x: int | None = None, y: int | None = None,
               horizontal: bool = False,
               text: str | None = None, cell: str | None = None) -> ActionResult:
        try:
            p = self.point(x, y, text, cell) if (x is not None or y is not None or
                                                 text is not None or cell is not None) else (None, None)
            self.input.scroll(amount, p[0], p[1], horizontal=horizontal)
            detail = f"scroll {amount}" + (f" at {p}" if p[0] is not None else "")
            db.log("scroll", True, detail)
            return ActionResult(True, "scroll", detail)
        except Exception as e:
            db.log("scroll", False, str(e))
            return ActionResult(False, "scroll", str(e))

    def key(self, key: str) -> ActionResult:
        try:
            self.input.key(key)
            db.log("key", True, key)
            return ActionResult(True, "key", key)
        except Exception as e:
            db.log("key", False, str(e))
            return ActionResult(False, "key", str(e))

    def hotkey(self, *keys: str) -> ActionResult:
        try:
            self.input.hotkey(*keys)
            detail = "+".join(keys)
            db.log("hotkey", True, detail)
            return ActionResult(True, "hotkey", detail)
        except Exception as e:
            db.log("hotkey", False, str(e))
            return ActionResult(False, "hotkey", str(e))

    def type_text(self, text: str) -> ActionResult:
        try:
            self.input.type_text(text)
            db.log("type", True, text[:80])
            return ActionResult(True, "type", text[:80])
        except Exception as e:
            db.log("type", False, str(e))
            return ActionResult(False, "type", str(e))

    def paste(self, text: str) -> ActionResult:
        try:
            self.input.paste(text)
            db.log("paste", True, text[:80])
            return ActionResult(True, "paste", text[:80])
        except Exception as e:
            db.log("paste", False, str(e))
            return ActionResult(False, "paste", str(e))

    # ---------- 窗口 ----------
    def list_windows(self) -> ActionResult:
        try:
            ws = windows.list()
            db.log("list_windows", True, f"{len(ws)} windows")
            return ActionResult(True, "list_windows", f"{len(ws)} 个窗口",
                                [w.to_dict() for w in ws])
        except Exception as e:
            db.log("list_windows", False, str(e))
            return ActionResult(False, "list_windows", str(e))

    def close_windows(self, skip: list[int] | None = None) -> ActionResult:
        try:
            n = windows.close_all(set(skip or []))
            db.log("close_windows", True, f"closed {n}")
            return ActionResult(True, "close_windows", f"已请求关闭 {n} 个窗口", {"closed": n})
        except Exception as e:
            db.log("close_windows", False, str(e))
            return ActionResult(False, "close_windows", str(e))

    # ---------- 复杂目标：视觉模型 ----------
    def achieve(self, goal: str, max_steps: int = 8) -> ActionResult:
        """把自然语言目标交给视觉模型，循环执行其动作建议直到 done。"""
        if not vision.enabled:
            return ActionResult(False, "achieve", "视觉模型未启用；请先用简单 API 或用 OCR click_text")
        trace: list[dict] = []
        for step in range(max_steps):
            frame = self._ensure_frame()
            sug = vision.analyze(frame.path, goal)
            act = sug.action or {"type": "none"}
            trace.append({"step": step, "thought": sug.thought, "action": act})
            t = act.get("type", "none")
            if t in ("done", "none"):
                db.log("achieve", True, goal, trace)
                return ActionResult(True, "achieve", sug.thought or "完成", trace)
            if t in ("click", "double_click", "right_click"):
                x, y = int(act.get("x", 0)), int(act.get("y", 0))
                if t == "double_click":
                    self.double_click(x, y)
                elif t == "right_click":
                    self.right_click(x, y)
                else:
                    self.click(x, y)
            elif t == "long_press":
                self.long_press(int(act.get("x", 0)), int(act.get("y", 0)),
                                float(act.get("seconds", 1.0)))
            elif t == "drag":
                self.drag(int(act.get("x", 0)), int(act.get("y", 0)),
                          int(act.get("x2", 0)), int(act.get("y2", 0)))
            elif t == "scroll":
                self.scroll(int(act.get("amount", 1)))
            elif t == "hotkey":
                self.hotkey(*[str(k) for k in act.get("keys", [])])
            elif t == "type":
                self.type_text(str(act.get("text", "")))
            self.see()
        db.log("achieve", False, f"达到最大步数 {max_steps}", trace)
        return ActionResult(False, "achieve", f"达到最大步数 {max_steps}", trace)


agent = DesktopAgent()
