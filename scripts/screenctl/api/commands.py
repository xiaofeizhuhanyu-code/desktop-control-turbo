"""指令集：一套可组合的动作 DSL。

每个指令是一个 JSON 对象 {"op": "...", 参数...}，由 execute() 统一分发到 agent。
API 与 CLI 都复用这里，保证“一套指令、两种入口”。

支持的 op：
  see                  截屏+2mm切块+OCR，刷新当前帧
  describe             返回当前屏幕文字摘要与网格参数
  grid_info            返回网格几何参数（行列/单格mm/px）
  grid_region          局部放大网格视图 {x1,y1,x2,y2,zoom?}
  click                绝对坐标点击  {x,y,button}
  click_norm           归一化点击    {nx,ny}
  click_cell           区块点击      {cell}
  click_text           文字点击      {text}        <- 简单场景主力
  double_click / right_click
  long_press           {x,y,seconds}
  drag / swipe         {x1,y1,x2,y2,duration}
  scroll               {amount,x?,y?}
  key                  {key}
  hotkey               {keys:[...]}
  type                 {text}          ASCII 逐字
  paste                {text}          剪贴板粘贴(支持中文)
  windows              列出窗口
  close_windows        {skip?:[wid]}  关闭普通应用窗口
  search               {text}         在历史 OCR 里检索
  history              {limit,action?} 操作日志
  achieve              {goal}         复杂目标 -> 视觉模型
  batch                顺序执行 {steps:[...]}
"""
from __future__ import annotations

from typing import Any

from ..core.agent import DesktopAgent
from ..store.db import db
from ..core.models import ActionResult


class CommandDispatcher:
    def __init__(self, agent: DesktopAgent | None = None):
        self.agent = agent or DesktopAgent()

    def execute(self, cmd: dict) -> ActionResult:
        if not isinstance(cmd, dict):
            return ActionResult(False, "invalid", "指令必须是对象")
        op = cmd.get("op")
        if not op:
            return ActionResult(False, "invalid", "缺少 op")
        handler = getattr(self, f"_op_{op}", None)
        if not handler:
            return ActionResult(False, op, f"未知指令: {op}")
        try:
            return handler(cmd)
        except Exception as e:
            return ActionResult(False, op, f"执行异常: {e}")

    # ---- 感知 ----
    def _op_see(self, c):
        return self.agent.see(with_ocr=c.get("ocr", True))

    def _op_describe(self, c):
        d = self.agent.describe()
        return ActionResult(True, "describe", "ok", d)

    def _op_grid_info(self, c):
        # O(1)：直接读显示尺寸 + 缓存网格，不截屏、不 OCR
        return ActionResult(True, "grid_info", "ok", self.agent.grid_info())

    def _op_grid_region(self, c):
        return self.agent.grid_region(int(c["x1"]), int(c["y1"]), int(c["x2"]), int(c["y2"]),
                                      int(c.get("zoom", 4)))

    def _op_snapshot_path(self, c):
        f = self.agent._ensure_frame()
        return ActionResult(True, "snapshot_path", f.path, {"path": f.path})

    # ---- 实时监控 ----
    def _op_live_start(self, c):
        from ..config import settings
        from ..core.live import live
        live.interval = float(c.get("interval", settings.live_interval))
        live.ocr_interval = float(c.get("ocr_interval", settings.live_ocr_interval))
        live.start()
        for _ in range(30):
            if live.status()["latest"]:
                break
            __import__("time").sleep(0.1)
        return ActionResult(True, "live_start", "实时监控已启动", live.status())

    def _op_live_stop(self, c):
        from ..core.live import live
        live.stop()
        return ActionResult(True, "live_stop", "实时监控已停止")

    def _op_live_status(self, c):
        from ..core.live import live
        return ActionResult(True, "live_status", "ok", live.status())

    def _op_live_frame(self, c):
        from ..core.live import read_state
        d = read_state()
        if not c.get("hashes", False):
            d.pop("hashes", None)
        return ActionResult(d.get("ok", False), "live_frame", "ok" if d.get("ok") else d.get("error", ""), d)

    def _op_live_cell(self, c):
        from ..core.live import state_cell
        d = state_cell(int(c["r"]), int(c["c"]))
        return ActionResult(d.get("ok", False), "live_cell", "ok", d)

    def _op_live_cells(self, c):
        from ..core.live import state_cells
        d = state_cells(int(c.get("r1", 0)), int(c.get("c1", 0)),
                        c.get("r2"), c.get("c2"))
        return ActionResult(d.get("ok", False), "live_cells", "ok", d)

    def _op_live_changed(self, c):
        from ..core.live import read_state
        s = read_state()
        d = {"ok": s.get("ok", False), "ts": s.get("ts"),
             "count": len(s.get("changed", [])),
             "cells": [{"r": x[0], "c": x[1]} for x in s.get("changed", [])]}
        return ActionResult(d["ok"], "live_changed", "ok", d)

    def _op_live_ocr(self, c):
        from ..core.live import read_state
        s = read_state()
        return ActionResult(s.get("ok", False), "live_ocr", "ok", {
            "text": s.get("ocr_text", ""), "words": s.get("ocr_words", []), "ts": s.get("ocr_ts"),
        })

    def _op_live_wait(self, c):
        from ..core.live import live
        d = live.wait_change(int(c["r"]), int(c["c"]), float(c.get("timeout", 5.0)))
        return ActionResult(True, "live_wait", "changed" if d.get("changed") else "timeout", d)

    # ---- 鼠标 ----
    def _op_click(self, c):
        return self.agent.click(
            c.get("x"), c.get("y"), c.get("button", "left"),
            text=c.get("text"), cell=c.get("cell"), nx=c.get("nx"), ny=c.get("ny"))

    def _op_click_norm(self, c):
        return self.agent.click_norm(float(c["nx"]), float(c["ny"]))

    def _op_click_cell(self, c):
        return self.agent.click_cell(c["cell"])

    def _op_click_text(self, c):
        return self.agent.click_text(c["text"], refresh=c.get("refresh", None))

    def _op_double_click(self, c):
        return self.agent.double_click(c.get("x"), c.get("y"),
                                       interval=c.get("interval"),
                                       text=c.get("text"), cell=c.get("cell"))

    def _op_right_click(self, c):
        return self.agent.right_click(c.get("x"), c.get("y"),
                                      text=c.get("text"), cell=c.get("cell"))

    def _op_middle_click(self, c):
        return self.agent.middle_click(c.get("x"), c.get("y"),
                                       text=c.get("text"), cell=c.get("cell"))

    def _op_long_press(self, c):
        return self.agent.long_press(
            c.get("x"), c.get("y"), float(c.get("seconds", c.get("duration", 1.0))),
            button=c.get("button", "left"), hold_keys=c.get("hold_keys"),
            text=c.get("text"), cell=c.get("cell"))

    def _op_drag(self, c):
        return self.agent.drag(
            c.get("x1"), c.get("y1"), c.get("x2"), c.get("y2"),
            duration=c.get("duration"), button=c.get("button", "left"),
            hold_before=float(c.get("hold_before", 0.0)),
            hold_after=float(c.get("hold_after", 0.0)),
            path=c.get("path"), steps=c.get("steps"), hold_keys=c.get("hold_keys"),
            text1=c.get("text1"), text2=c.get("text2"),
            cell1=c.get("cell1"), cell2=c.get("cell2"))

    def _op_swipe(self, c):
        return self.agent.swipe(
            c.get("x1"), c.get("y1"), c.get("x2"), c.get("y2"),
            duration=c.get("duration"),
            text1=c.get("text1"), text2=c.get("text2"),
            cell1=c.get("cell1"), cell2=c.get("cell2"))

    def _op_scroll(self, c):
        x = c.get("x"); y = c.get("y")
        return self.agent.scroll(int(c["amount"]), int(x) if x is not None else None,
                                 int(y) if y is not None else None,
                                 horizontal=bool(c.get("horizontal", False)),
                                 text=c.get("text"), cell=c.get("cell"))

    # ---- 键盘 ----
    def _op_key(self, c):
        return self.agent.key(c["key"])

    def _op_hotkey(self, c):
        keys = c["keys"]
        if isinstance(keys, str):
            keys = keys.split("+")
        return self.agent.hotkey(*keys)

    def _op_type(self, c):
        return self.agent.type_text(c["text"])

    def _op_paste(self, c):
        return self.agent.paste(c["text"])

    # ---- 窗口 ----
    def _op_windows(self, c):
        return self.agent.list_windows()

    def _op_close_windows(self, c):
        return self.agent.close_windows(c.get("skip"))

    # ---- 记忆/日志 ----
    def _op_search(self, c):
        rows = db.search_text(c["text"], int(c.get("limit", 20)))
        return ActionResult(True, "search", f"{len(rows)} 条", rows)

    def _op_history(self, c):
        rows = db.actions(int(c.get("limit", 50)), c.get("action"))
        return ActionResult(True, "history", f"{len(rows)} 条", rows)

    # ---- 复杂目标 ----
    def _op_achieve(self, c):
        return self.agent.achieve(c["goal"], int(c.get("max_steps", 8)))

    # ---- 组合 ----
    def _op_batch(self, c):
        steps = c.get("steps", [])
        results = []
        for s in steps:
            r = self.execute(s)
            results.append(r.to_dict())
            if not r.ok and c.get("stop_on_error", True):
                return ActionResult(False, "batch", f"步骤失败: {r.action}: {r.detail}", results)
        return ActionResult(True, "batch", f"执行 {len(results)} 步", results)


dispatcher = CommandDispatcher()
