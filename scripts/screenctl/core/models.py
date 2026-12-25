"""共享数据模型。"""
from __future__ import annotations

from dataclasses import dataclass, asdict, field
from typing import Any


@dataclass
class Coordinate:
    """统一坐标：支持三种定位方式，解析后得到绝对像素 (x, y)。

    kind:
      absolute -> x, y 为像素
      norm     -> x, y 为 0~1
      cell     -> value 为区块 id（需要 frame 解析中心）
      text     -> value 为要匹配的文字（需要 OCR/frame）
    """
    kind: str
    x: float = 0.0
    y: float = 0.0
    value: str = ""

    @staticmethod
    def absolute(x: int, y: int) -> "Coordinate":
        return Coordinate("absolute", x=float(x), y=float(y))

    @staticmethod
    def norm(nx: float, ny: float) -> "Coordinate":
        return Coordinate("norm", x=float(nx), y=float(ny))

    @staticmethod
    def cell(cell_id: str) -> "Coordinate":
        return Coordinate("cell", value=cell_id)

    @staticmethod
    def text(text: str) -> "Coordinate":
        return Coordinate("text", value=text)

    def resolve(self, frame=None, screen_w: int = 1920, screen_h: int = 1080) -> tuple[int, int]:
        if self.kind == "absolute":
            return int(self.x), int(self.y)
        if self.kind == "norm":
            return int(self.x * screen_w), int(self.y * screen_h)
        if self.kind == "cell":
            if frame is None:
                raise ValueError("cell 坐标需要一个 Frame")
            c = frame.find_cell(self.value)
            if not c:
                raise ValueError(f"未找到区块: {self.value}")
            return c.cx, c.cy
        if self.kind == "text":
            if frame is None:
                raise ValueError("text 坐标需要一个 Frame")
            # 优先用 OCR 词框中心（像素级精确），退化到 cell 中心。
            w = frame.find_word(self.value) if hasattr(frame, "find_word") else None
            if w is not None:
                return w.center
            c = find_text_cell(frame, self.value)
            if not c:
                raise ValueError(f"未在屏幕上找到文字: {self.value}")
            return c.cx, c.cy
        raise ValueError(f"未知坐标类型: {self.kind}")

    def to_dict(self) -> dict:
        return asdict(self)


def find_text_cell(frame, text: str):
    """在 frame 的 cell 中按文字匹配，优先完全相等，其次包含、忽略大小写。"""
    t = text.strip().lower()
    if not t:
        return None
    for c in frame.cells:
        if c.text.strip().lower() == t:
            return c
    for c in frame.cells:
        if t in c.text.strip().lower():
            return c
    return None


@dataclass
class ActionResult:
    ok: bool
    action: str
    detail: str = ""
    data: Any = None
    ts: float = field(default_factory=__import__("time").time)

    def to_dict(self) -> dict:
        return asdict(self)
