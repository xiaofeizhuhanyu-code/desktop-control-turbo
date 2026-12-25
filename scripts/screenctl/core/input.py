"""模拟输入：鼠标移动/点击/双击/右键/长按/拖拽/多段路径/滑动/滚轮，键盘与快捷键。

全部基于 XTest 事件注入（见 xlib.py），真实作用于当前 X display。
Turbo 策略：去掉所有非必要 sleep，仅保留协议/手势真正需要的时长；
长按、拖拽的 duration/seconds 由调用方显式控制，精度不受影响。

安全：
  * fail-safe：动作前检查鼠标是否停在左上角，是则拒绝执行并抛错。
  * 所有动作记录到操作日志（由 agent 层统一写）。
"""
from __future__ import annotations

import shutil
import subprocess
import time
from typing import Iterable, Sequence

from ..config import settings
from .xlib import (
    get_x, BUTTON_LEFT, BUTTON_MIDDLE, BUTTON_RIGHT,
    BUTTON_WHEEL_UP, BUTTON_WHEEL_DOWN,
)

BUTTON_WHEEL_LEFT = 6
BUTTON_WHEEL_RIGHT = 7

BUTTONS = {"left": BUTTON_LEFT, "middle": BUTTON_MIDDLE, "right": BUTTON_RIGHT}


class FailSafeTriggered(RuntimeError):
    pass


class Input:
    def __init__(self, fail_safe: bool | None = None):
        self.fail_safe = settings.fail_safe_enabled if fail_safe is None else fail_safe

    def _guard(self) -> None:
        if not self.fail_safe:
            return
        x, y = get_x().pointer()
        fx, fy = settings.fail_safe_corner
        if abs(x - fx) <= 2 and abs(y - fy) <= 2:
            raise FailSafeTriggered("鼠标位于左上角 fail-safe 区域，已中止自动化")

    # ---------- 内部辅助 ----------
    def _modifiers(self, keys: Sequence[str] | None, press: bool) -> list[int]:
        if not keys:
            return []
        codes = [get_x().keycode(k) for k in keys]
        for kc in codes:
            get_x().key(kc, press)
        get_x().sync()
        return codes

    def _release_modifiers(self, codes: Sequence[int]) -> None:
        for kc in reversed(codes):
            get_x().key(kc, False)
        get_x().sync()

    # ---------- 鼠标 ----------
    def move(self, x: int, y: int, duration: float | None = None) -> None:
        self._guard()
        x, y = int(x), int(y)
        dur = settings.default_move_duration if duration is None else duration
        x0, y0 = get_x().pointer()
        if dur <= 0:
            # 单次 XSync + 最多 3 次轻量校验（总上限 ~10ms，替代旧版 120ms 轮询）
            xlib = get_x()
            for _ in range(3):
                xlib.move(x, y)
                xlib.sync()
                if xlib.pointer() == (x, y):
                    break
                time.sleep(0.002)
            return
        steps = max(2, int(dur * 60))
        for i in range(1, steps + 1):
            nx = int(x0 + (x - x0) * i / steps)
            ny = int(y0 + (y - y0) * i / steps)
            get_x().move(nx, ny)
            time.sleep(dur / steps)
        get_x().sync()

    def click(self, x: int, y: int, button: str = "left",
              delay: float | None = None) -> None:
        self._guard()
        btn = BUTTONS[button]
        d = settings.default_click_delay if delay is None else delay
        self.move(x, y, duration=0)
        get_x().button(btn, True)
        if d > 0:
            time.sleep(d)
        get_x().button(btn, False)
        get_x().sync()

    def double_click(self, x: int, y: int, interval: float | None = None) -> None:
        self._guard()
        gap = settings.default_double_click_interval if interval is None else interval
        d = min(0.02, settings.default_click_delay)
        self.click(x, y, delay=d)
        if gap > 0:
            time.sleep(gap)
        self.click(x, y, delay=d)

    def right_click(self, x: int, y: int) -> None:
        self.click(x, y, button="right")

    def middle_click(self, x: int, y: int) -> None:
        self.click(x, y, button="middle")

    def long_press(self, x: int, y: int, seconds: float = 1.0,
                   button: str = "left", hold_keys: Sequence[str] | None = None) -> None:
        """长按：按下后保持 seconds 秒再抬起；可同时按住修饰键、指定鼠标键。"""
        self._guard()
        btn = BUTTONS[button]
        mods = self._modifiers(hold_keys, True)
        try:
            self.move(x, y, duration=0)
            get_x().button(btn, True)
            get_x().sync()
            if seconds > 0:
                time.sleep(seconds)
            get_x().button(btn, False)
            get_x().sync()
        finally:
            if mods:
                self._release_modifiers(mods)

    def drag(self, x1: int, y1: int, x2: int, y2: int,
             duration: float | None = None, button: str = "left",
             hold_before: float = 0.0, hold_after: float = 0.0,
             path: Iterable[tuple[int, int]] | None = None,
             steps: int | None = None,
             hold_keys: Sequence[str] | None = None) -> None:
        """拖拽：起点按下 -> 沿路径移动 -> 终点抬起。

        duration : 移动总时长（默认 0.20s；0 = 极速，仍发出足够 Motion 事件）
        hold_before : 起点按下后先保持（用于“长按后拖动”，如手机/菜单拖放）
        hold_after  : 终点抬起前保持
        path        : 中间路点 [(x,y), ...]，支持折线/曲线拖放
        hold_keys   : 拖拽期间按住的修饰键（如 shift 约束方向、ctrl 复制）
        """
        self._guard()
        btn = BUTTONS[button]
        dur = settings.default_drag_duration if duration is None else duration
        waypoints = [(int(x1), int(y1))]
        if path:
            for p in path:
                pt = (int(p[0]), int(p[1]))
                if pt != waypoints[-1]:
                    waypoints.append(pt)
        end = (int(x2), int(y2))
        if end != waypoints[-1]:
            waypoints.append(end)
        if len(waypoints) == 1:
            waypoints.append(waypoints[0])

        # 每段分配步数，保证极速模式下也有 ≥2 个 motion 事件/段
        n_steps = steps if steps is not None else (
            max(6, int(dur * 90)) if dur > 0 else max(2, len(waypoints) - 1)
        )
        segments = len(waypoints) - 1
        per_seg = max(1, n_steps // segments)
        step_delay = (dur / (per_seg * segments)) if dur > 0 else 0.0

        mods = self._modifiers(hold_keys, True)
        try:
            xlib = get_x()
            self.move(*waypoints[0], duration=0)
            xlib.button(btn, True)
            xlib.sync()
            if hold_before > 0:
                time.sleep(hold_before)
            for i in range(segments):
                ax, ay = waypoints[i]
                bx, by = waypoints[i + 1]
                for s in range(1, per_seg + 1):
                    nx = int(ax + (bx - ax) * s / per_seg)
                    ny = int(ay + (by - ay) * s / per_seg)
                    xlib.move(nx, ny)
                    if step_delay > 0:
                        time.sleep(step_delay)
            if hold_after > 0:
                time.sleep(hold_after)
            xlib.button(btn, False)
            xlib.sync()
        finally:
            if mods:
                self._release_modifiers(mods)

    def swipe(self, x1: int, y1: int, x2: int, y2: int,
              duration: float | None = None) -> None:
        """滑动：语义化的左键拖拽。"""
        self.drag(x1, y1, x2, y2, duration=duration, button="left")

    def scroll(self, amount: int, x: int | None = None, y: int | None = None,
               horizontal: bool = False) -> None:
        """滚轮：amount>0 向上/向右，<0 向下/向左。"""
        self._guard()
        if x is not None and y is not None:
            self.move(x, y, duration=0)
        if horizontal:
            btn = BUTTON_WHEEL_RIGHT if amount < 0 else BUTTON_WHEEL_LEFT
        else:
            btn = BUTTON_WHEEL_UP if amount > 0 else BUTTON_WHEEL_DOWN
        d = settings.scroll_delay
        xlib = get_x()
        for _ in range(abs(amount)):
            xlib.button(btn, True)
            if d > 0:
                time.sleep(d)
            xlib.button(btn, False)
            if d > 0:
                time.sleep(d)
        xlib.sync()

    def position(self) -> tuple[int, int]:
        return get_x().pointer()

    # ---------- 键盘 ----------
    def key(self, key: str, presses: int = 1) -> None:
        """单键：'a'、'Return'、'Enter'、'Tab'、'Escape' 等。"""
        self._guard()
        kc = get_x().keycode(key)
        d = settings.key_delay
        xlib = get_x()
        for _ in range(presses):
            xlib.key(kc, True)
            if d > 0:
                time.sleep(d)
            xlib.key(kc, False)
            if d > 0:
                time.sleep(d)
        xlib.sync()

    def hotkey(self, *keys: str) -> None:
        """快捷键：hotkey('ctrl','l') / hotkey('ctrl','shift','t')。"""
        self._guard()
        if not keys:
            raise ValueError("hotkey 至少需要一个键")
        d = settings.hotkey_delay
        codes = [get_x().keycode(k) for k in keys]
        xlib = get_x()
        for kc in codes[:-1]:
            xlib.key(kc, True)
            if d > 0:
                time.sleep(d)
        xlib.key(codes[-1], True)
        if d > 0:
            time.sleep(d)
        xlib.key(codes[-1], False)
        for kc in reversed(codes[:-1]):
            xlib.key(kc, False)
            if d > 0:
                time.sleep(d)
        xlib.sync()

    def type_text(self, text: str, interval: float | None = None) -> None:
        """逐字符输入 ASCII；默认零间隔批量注入中文以外字符（中文请用 paste）。"""
        self._guard()
        gap = 0.0 if interval is None else interval
        xlib = get_x()
        shift = xlib.keycode("Shift_L")
        for ch in text:
            if ch == " ":
                kc = xlib.keycode("space")
                upper = False
            elif ch == "\n":
                kc = xlib.keycode("Return")
                upper = False
            elif ord(ch) < 128:
                kc = xlib.keycode(ch)
                upper = ch.isupper()
            else:
                continue
            if upper:
                xlib.key(shift, True)
            xlib.key(kc, True)
            xlib.key(kc, False)
            if upper:
                xlib.key(shift, False)
            if gap > 0:
                time.sleep(gap)
        xlib.sync()

    def paste(self, text: str) -> None:
        """粘贴任意文本（含中文）：优先 xclip/xsel，否则用内置纯 X11 剪贴板。"""
        self._guard()
        if shutil.which("xclip"):
            p = subprocess.Popen(["xclip", "-selection", "clipboard"], stdin=subprocess.PIPE)
            p.communicate(text.encode("utf-8"))
        elif shutil.which("xsel"):
            p = subprocess.Popen(["xsel", "--clipboard", "--input"], stdin=subprocess.PIPE)
            p.communicate(text.encode("utf-8"))
        else:
            from .clipboard import set_clipboard
            set_clipboard(text, settings.display)
        self.hotkey("ctrl", "v")


input_ctl = Input()
