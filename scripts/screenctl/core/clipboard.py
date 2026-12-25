"""无外部依赖的 X11 CLIPBOARD 所有者（替代 xclip/xsel）。

在独立线程用 Xlib 持有 CLIPBOARD selection，响应 UTF8_STRING / STRING / TEXT / TARGETS
请求；调用 paste 时另一个应用 Ctrl+V 就能取到文本。持有 ~5 秒后自动释放。
"""
from __future__ import annotations

import ctypes
import ctypes.util
import threading
import time

_X11 = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
_X11.XInitThreads.argtypes = []
_X11.XInitThreads.restype = ctypes.c_int
_X11.XInitThreads()
_X11.XOpenDisplay.argtypes = [ctypes.c_char_p]
_X11.XOpenDisplay.restype = ctypes.c_void_p
_X11.XCloseDisplay.argtypes = [ctypes.c_void_p]
_X11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
_X11.XDefaultRootWindow.restype = ctypes.c_ulong
_X11.XCreateSimpleWindow.argtypes = [
    ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
    ctypes.c_uint, ctypes.c_uint, ctypes.c_uint, ctypes.c_ulong, ctypes.c_ulong,
]
_X11.XCreateSimpleWindow.restype = ctypes.c_ulong
_X11.XDestroyWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
_X11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int]
_X11.XInternAtom.restype = ctypes.c_ulong
_X11.XSetSelectionOwner.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
_X11.XGetSelectionOwner.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
_X11.XGetSelectionOwner.restype = ctypes.c_ulong
_X11.XChangeProperty.argtypes = [
    ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong,
    ctypes.c_int, ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
]
_X11.XSendEvent.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_long, ctypes.c_void_p]
_X11.XFlush.argtypes = [ctypes.c_void_p]
_X11.XPending.argtypes = [ctypes.c_void_p]
_X11.XPending.restype = ctypes.c_int
_X11.XNextEvent.argtypes = [ctypes.c_void_p, ctypes.c_void_p]

SELECTION_CLEAR = 29
SELECTION_REQUEST = 30
EVENT_SIZE = 192  # sizeof(XEvent) on LP64


def _atom(dpy, name: str) -> int:
    return _X11.XInternAtom(dpy, name.encode(), 0)


def _serve(display: str, text: str, ttl: float) -> None:
    dpy = _X11.XOpenDisplay(display.encode())
    if not dpy:
        return
    try:
        root = _X11.XDefaultRootWindow(dpy)
        win = _X11.XCreateSimpleWindow(dpy, root, 0, 0, 1, 1, 0, 0, 0)
        clip = _atom(dpy, "CLIPBOARD")
        a_utf8 = _atom(dpy, "UTF8_STRING")
        a_string = _atom(dpy, "STRING")
        a_text = _atom(dpy, "TEXT")
        a_targets = _atom(dpy, "TARGETS")
        data = text.encode("utf-8")
        _X11.XSetSelectionOwner(dpy, clip, win, 0)
        _X11.XFlush(dpy)
        deadline = time.monotonic() + ttl
        buf = (ctypes.c_char * EVENT_SIZE)()
        while time.monotonic() < deadline:
            if _X11.XGetSelectionOwner(dpy, clip) != win:
                break
            if _X11.XPending(dpy) > 0:
                _X11.XNextEvent(dpy, buf)
                ev = (ctypes.c_long * (EVENT_SIZE // 8)).from_buffer(buf)
                etype = ctypes.cast(buf, ctypes.POINTER(ctypes.c_int)).contents.value
                if etype == SELECTION_REQUEST:
                    # XSelectionRequestEvent (LP64): type(0) pad(4) serial(8)
                    # send_event(16) pad(20) display(24) owner(32) requestor(40)
                    # selection(48) target(56) property(64) time(72)
                    requestor = ev[5]    # offset 40
                    selection = ev[6]    # offset 48
                    target = ev[7]       # offset 56
                    prop = ev[8]         # offset 64
                    if selection != clip:
                        continue
                    if prop == 0:
                        prop = target
                    if target == a_targets:
                        atoms = (ctypes.c_ulong * 4)(a_targets, a_utf8, a_string, a_text)
                        _X11.XChangeProperty(dpy, requestor, prop, 4, 32, 0,
                                             ctypes.cast(atoms, ctypes.c_char_p), 4)
                        reply_target = a_targets
                    elif target in (a_utf8, a_string, a_text, 0):
                        reply_target = a_utf8 if target == 0 else target
                        _X11.XChangeProperty(dpy, requestor, prop, reply_target, 8, 0,
                                             data, len(data))
                    else:
                        reply_target = target  # 拒绝：property=None
                        prop = 0
                    notify = (ctypes.c_long * 10)()
                    notify[0] = 31  # SelectionNotify
                    notify[4] = requestor
                    notify[5] = clip
                    notify[6] = reply_target
                    notify[7] = prop
                    _X11.XSendEvent(dpy, requestor, 0, 0, ctypes.cast(notify, ctypes.c_void_p))
                    _X11.XFlush(dpy)
                elif etype == SELECTION_CLEAR:
                    break
            else:
                time.sleep(0.01)
        _X11.XSetSelectionOwner(dpy, clip, 0, 0)
        _X11.XDestroyWindow(dpy, win)
        _X11.XFlush(dpy)
    finally:
        _X11.XCloseDisplay(dpy)


def set_clipboard(text: str, display: str = ":1", ttl: float = 5.0) -> None:
    """后台持有剪贴板；立即返回，不阻塞。"""
    t = threading.Thread(target=_serve, args=(display, text, ttl),
                         daemon=True, name="clipboard-owner")
    t.start()
    time.sleep(0.02)
