"""窗口管理：枚举 / 激活 / 最小化 / 关闭（基于 EWMH + XTest）。

在本沙盒显示管理器未启动且无托管窗口时，枚举结果可能为空，
这是环境限制而非代码缺陷；API 会如实返回空列表。
"""
from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass, asdict

from .xlib import get_x, Window, XA_WINDOW, XWindowAttributes, _X11, Bool, ctypes


@dataclass
class WinInfo:
    wid: int
    title: str
    x: int
    y: int
    width: int
    height: int
    mapped: bool

    def to_dict(self) -> dict:
        return asdict(self)


class Windows:
    def _client_ids(self) -> list[int]:
        x = get_x()
        ids, _ = x.get_property(x.root, "_NET_CLIENT_LIST", XA_WINDOW)
        if ids:
            return ids
        # 回退：用 xwininfo -root -tree 解析（更宽松）
        return self._clients_via_xwininfo()

    def _clients_via_xwininfo(self) -> list[int]:
        try:
            out = subprocess.run(["xwininfo", "-root", "-children"],
                                 capture_output=True, text=True, timeout=10).stdout
        except FileNotFoundError:
            return []
        import re
        return [int(m, 16) for m in re.findall(r"0x([0-9a-fA-F]+)", out)]

    def _title(self, wid: int) -> str:
        x = get_x()
        vals, typ = x.get_property(Window(wid), "_NET_WM_NAME", x.atom("UTF8_STRING"))
        if vals and typ:
            # 8bit 属性：vals 内每个元素是字节
            try:
                return bytes(vals).decode("utf-8", errors="replace").strip("\x00")
            except Exception:
                pass
        name = ctypes.c_char_p()
        if _X11.XFetchName(x.dpy, Window(wid), ctypes.byref(name)) and name.value:
            return name.value.decode(errors="replace")
        return ""

    def _geometry(self, wid: int) -> tuple[int, int, int, int, bool]:
        attrs = XWindowAttributes()
        if _X11.XGetWindowAttributes(get_x().dpy, Window(wid), ctypes.byref(attrs)) == 0:
            return 0, 0, 0, 0, False
        return attrs.x, attrs.y, attrs.width, attrs.height, attrs.map_state == 2

    def list(self) -> list[WinInfo]:
        result: list[WinInfo] = []
        for wid in self._client_ids():
            if wid == 0:
                continue
            title = self._title(wid)
            gx, gy, gw, gh, mapped = self._geometry(wid)
            if gw <= 0 or gh <= 0:
                continue
            result.append(WinInfo(wid, title, gx, gy, gw, gh, mapped))
        return result

    def active(self) -> WinInfo | None:
        x = get_x()
        vals, _ = x.get_property(x.root, "_NET_ACTIVE_WINDOW", XA_WINDOW)
        if not vals:
            return None
        wid = vals[0]
        for w in self.list():
            if w.wid == wid:
                return w
        return None

    def _send_client_message(self, wid: int, atom_name: str,
                             data: tuple[int, int, int, int, int] = (1, 0, 0, 0, 0)) -> bool:
        """通过 _NET_* ClientMessage 通知 WM 执行动作（优雅方式）。"""
        x = get_x()
        # 构造 XClientEvent
        class XClientMessageEvent(ctypes.Structure):
            _fields_ = [
                ("type", ctypes.c_int), ("serial", ctypes.c_ulong),
                ("send_event", Bool), ("display", ctypes.c_void_p),
                ("window", Window), ("message_type", ctypes.c_ulong),
                ("format", ctypes.c_int),
                ("l0", ctypes.c_long), ("l1", ctypes.c_long), ("l2", ctypes.c_long),
                ("l3", ctypes.c_long), ("l4", ctypes.c_long),
            ]
        ev = XClientMessageEvent()
        ev.type = 33  # ClientMessage
        ev.display = x.dpy
        ev.window = Window(wid)
        ev.message_type = x.atom(atom_name)
        ev.format = 32
        ev.l0, ev.l1, ev.l2, ev.l3, ev.l4 = data
        _X11.XSendEvent.argtypes = [ctypes.c_void_p, Window, Bool, ctypes.c_long, ctypes.c_void_p]
        _X11.XSendEvent(x.dpy, x.root, 0, 1 << 20, ctypes.byref(ev))
        x.sync()
        return True

    def activate(self, wid: int) -> bool:
        return self._send_client_message(wid, "_NET_ACTIVE_WINDOW")

    def minimize(self, wid: int) -> bool:
        x = get_x()
        iconify = x.atom("_NET_WM_STATE_HIDDEN")
        # data: action=1(add), property1=_NET_WM_STATE_HIDDEN, ...
        return self._send_client_message(wid, "_NET_WM_STATE", (1, int(iconify), 0, 0, 0))

    def close(self, wid: int) -> bool:
        """请求 WM 关闭窗口（等价于点右上角 X，优雅关闭）。"""
        return self._send_client_message(wid, "_NET_CLOSE_WINDOW")

    def close_all(self, skip: set[int] | None = None) -> int:
        """关闭所有普通应用窗口。skip 可指定保留的窗口 id。"""
        skip = skip or set()
        count = 0
        for w in self.list():
            if w.wid in skip:
                continue
            if self.close(w.wid):
                count += 1
                time.sleep(0.05)
        return count


windows = Windows()
