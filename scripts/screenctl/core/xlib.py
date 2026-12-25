"""X11 底层封装：仅用 ctypes 调用 libX11 / libXtst，无第三方依赖。

提供：
  * 键盘按键码查询（keysym -> keycode）
  * XTest 事件注入：鼠标移动/按键、键盘按下/抬起
  * EWMH 窗口属性读取（_NET_CLIENT_LIST / _NET_WM_NAME / _NET_ACTIVE_WINDOW 等）
"""
from __future__ import annotations

import ctypes
import ctypes.util
import threading
from typing import Any

_X11 = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
_XTST = ctypes.CDLL(ctypes.util.find_library("Xtst") or "libXtst.so.6")
# ThreadingHTTPServer 会在多个线程并发触发输入/查询；libX11 必须显式开启线程安全
_X11.XInitThreads.argtypes = []
_X11.XInitThreads.restype = ctypes.c_int
_X11.XInitThreads()

Window = ctypes.c_ulong
Atom = ctypes.c_ulong
Bool = ctypes.c_int
Status = ctypes.c_int

# ---- 常量 ----
CurrentTime = 0
Success = 0
XA_ATOM = 4
XA_WINDOW = 33
XA_STRING = 31
XA_CARDINAL = 6

# ---- 原型声明 ----
_X11.XOpenDisplay.argtypes = [ctypes.c_char_p]
_X11.XOpenDisplay.restype = ctypes.c_void_p
_X11.XCloseDisplay.argtypes = [ctypes.c_void_p]
_X11.XDefaultScreen.argtypes = [ctypes.c_void_p]
_X11.XDefaultScreen.restype = ctypes.c_int
_X11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
_X11.XDefaultRootWindow.restype = Window
_X11.XFlush.argtypes = [ctypes.c_void_p]
_X11.XSync.argtypes = [ctypes.c_void_p, Bool]
_X11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, Bool]
_X11.XInternAtom.restype = Atom
_X11.XStringToKeysym.argtypes = [ctypes.c_char_p]
_X11.XStringToKeysym.restype = ctypes.c_ulong
_X11.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
_X11.XKeysymToKeycode.restype = ctypes.c_ubyte
_X11.XGetWindowProperty.argtypes = [
    ctypes.c_void_p, Window, Atom, ctypes.c_long, ctypes.c_long, Bool, Atom,
    ctypes.POINTER(Atom), ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_ulong),
    ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte)),
]
_X11.XGetWindowProperty.restype = Status
_X11.XFree.argtypes = [ctypes.c_void_p]
_X11.XQueryPointer.argtypes = [
    ctypes.c_void_p, Window, ctypes.POINTER(Window), ctypes.POINTER(Window),
    ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
    ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int),
    ctypes.POINTER(ctypes.c_uint),
]
_X11.XGetWindowAttributes.argtypes = [ctypes.c_void_p, Window, ctypes.c_void_p]
_X11.XGetWindowAttributes.restype = Status
_X11.XFetchName.argtypes = [ctypes.c_void_p, Window, ctypes.POINTER(ctypes.c_char_p)]
_X11.XFetchName.restype = Status
_X11.XGetGeometry.argtypes = [
    ctypes.c_void_p, Window, ctypes.POINTER(Window), ctypes.POINTER(ctypes.c_int),
    ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
    ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
]

_XTST.XTestFakeMotionEvent.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ulong]
_XTST.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, Bool, ctypes.c_ulong]
_XTST.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, Bool, ctypes.c_ulong]

# XWindowAttributes 布局（只取前面需要的字段）
class XWindowAttributes(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int), ("y", ctypes.c_int),
        ("width", ctypes.c_int), ("height", ctypes.c_int),
        ("border_width", ctypes.c_int), ("depth", ctypes.c_int),
        ("visual", ctypes.c_void_p), ("root", Window),
        ("class", ctypes.c_int), ("bit_gravity", ctypes.c_int),
        ("win_gravity", ctypes.c_int), ("backing_store", ctypes.c_int),
        ("backing_planes", ctypes.c_ulong), ("backing_pixel", ctypes.c_ulong),
        ("save_under", Bool), ("colormap", ctypes.c_void_p),
        ("map_installed", Bool), ("map_state", ctypes.c_int),
        ("all_event_masks", ctypes.c_long), ("your_event_mask", ctypes.c_long),
        ("do_not_propagate_mask", ctypes.c_long), ("override_redirect", Bool),
        ("screen", ctypes.c_void_p),
    ]


# 按钮编号
BUTTON_LEFT = 1
BUTTON_MIDDLE = 2
BUTTON_RIGHT = 3
BUTTON_WHEEL_UP = 4
BUTTON_WHEEL_DOWN = 5

# 修饰键 keysym 名称
MODIFIERS = {
    "ctrl": "Control_L", "control": "Control_L",
    "shift": "Shift_L", "alt": "Alt_L", "meta": "Super_L",
    "super": "Super_L", "win": "Super_L",
}


class XConnection:
    """一个线程安全的 X 连接封装。全局单例由 get_x() 获取。"""

    def __init__(self, display: str):
        self.display = display
        self.dpy = _X11.XOpenDisplay(display.encode() if isinstance(display, str) else display)
        if not self.dpy:
            raise RuntimeError(f"无法打开 X display: {display}")
        self.screen = _X11.XDefaultScreen(self.dpy)
        self.root = _X11.XDefaultRootWindow(self.dpy)
        self._lock = threading.RLock()

    def atom(self, name: str) -> Atom:
        with self._lock:
            return _X11.XInternAtom(self.dpy, name.encode(), 0)

    def keycode(self, key: str) -> int:
        """把键名/字符转成 keycode。支持 'a'、'Return'、'ctrl' 等。"""
        with self._lock:
            name = MODIFIERS.get(key.lower(), key) if len(key) > 1 else key
            ks = _X11.XStringToKeysym(name.encode())
            if ks == 0 and len(key) == 1:
                ks = ord(key)
            if ks == 0:
                raise ValueError(f"未知按键: {key}")
            kc = _X11.XKeysymToKeycode(self.dpy, ks)
            if kc == 0:
                raise ValueError(f"按键无 keycode: {key} (keysym={ks})")
            return kc

    def pointer(self) -> tuple[int, int]:
        with self._lock:
            root_r = Window(); child = Window()
            rx = ctypes.c_int(); ry = ctypes.c_int()
            wx = ctypes.c_int(); wy = ctypes.c_int(); mask = ctypes.c_uint()
            _X11.XQueryPointer(self.dpy, self.root, ctypes.byref(root_r), ctypes.byref(child),
                               ctypes.byref(rx), ctypes.byref(ry), ctypes.byref(wx),
                               ctypes.byref(wy), ctypes.byref(mask))
            return rx.value, ry.value

    def screen_size(self) -> tuple[int, int]:
        with self._lock:
            attrs = XWindowAttributes()
            _X11.XGetWindowAttributes(self.dpy, self.root, ctypes.byref(attrs))
            return attrs.width, attrs.height

    # -- XTest --
    def move(self, x: int, y: int, delay: int = 0) -> None:
        with self._lock:
            _XTST.XTestFakeMotionEvent(self.dpy, self.screen, int(x), int(y), delay)
            _X11.XFlush(self.dpy)

    def button(self, btn: int, press: bool, delay: int = 0) -> None:
        with self._lock:
            _XTST.XTestFakeButtonEvent(self.dpy, btn, 1 if press else 0, delay)
            _X11.XFlush(self.dpy)

    def key(self, keycode: int, press: bool, delay: int = 0) -> None:
        with self._lock:
            _XTST.XTestFakeKeyEvent(self.dpy, keycode, 1 if press else 0, delay)
            _X11.XFlush(self.dpy)

    def sync(self) -> None:
        with self._lock:
            _X11.XSync(self.dpy, 0)

    def get_property(self, window: Window, prop: str, req_type: Atom = XA_ATOM) -> tuple[list[int], str]:
        """返回 (32位值列表, 实际类型名)。用于 EWMH 属性。"""
        with self._lock:
            actual_type = Atom(); actual_format = ctypes.c_int()
            nitems = ctypes.c_ulong(); bytes_after = ctypes.c_ulong()
            data = ctypes.POINTER(ctypes.c_ubyte)()
            res = _X11.XGetWindowProperty(
                self.dpy, window, self.atom(prop), 0, 0x7FFFFFFF, 0, req_type,
                ctypes.byref(actual_type), ctypes.byref(actual_format),
                ctypes.byref(nitems), ctypes.byref(bytes_after), ctypes.byref(data),
            )
            if res != Success or not data:
                return [], ""
            values: list[int] = []
            if actual_format.value == 32:
                arr = ctypes.cast(data, ctypes.POINTER(ctypes.c_ulong))
                values = [int(arr[i]) for i in range(nitems.value)]
            elif actual_format.value == 8:
                values = [int(data[i]) for i in range(nitems.value)]
            _X11.XFree(data)
            return values, self.atom_name(actual_type.value)

    def atom_name(self, a: Atom) -> str:
        if not a:
            return ""
        with self._lock:
            _X11.XGetAtomName.argtypes = [ctypes.c_void_p, Atom]
            _X11.XGetAtomName.restype = ctypes.c_char_p
            name = _X11.XGetAtomName(self.dpy, a)
            return name.decode(errors="replace") if name else ""

    def close(self) -> None:
        with self._lock:
            _X11.XCloseDisplay(self.dpy)


_x: XConnection | None = None
_x_lock = threading.Lock()


def get_x(display: str | None = None) -> XConnection:
    global _x
    with _x_lock:
        if _x is None:
            from ..config import settings
            _x = XConnection(display or settings.display)
        return _x
