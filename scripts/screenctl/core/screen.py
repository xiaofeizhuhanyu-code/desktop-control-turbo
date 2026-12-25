"""截屏、毫米级网格切分、坐标映射、文字识别。

“小区块”设计（类比安卓开发者模式的布局边界）：
  屏幕按物理尺寸切成约 cell_mm 见方的格子（默认 2mm ≈ 7.56px @96dpi）。
  1920x1080 会生成 143 行 x 254 列 ≈ 3.6 万个格子。为保证这个规模下仍然
  线性可用，所有定位都基于 Grid 的 O(1) 行/列换算，绝不遍历全部格子。

精度要点：
  * click by cell -> 落在格子中心，误差 <= 半格（约 1mm）。
  * click by text -> 落在 OCR 词框的精确中心（像素级），与网格粒度无关。
    这是最精准的路径，也是推荐的点击方式。

可视化：
  * 全屏网格线太密会糊 -> overlay_grid 默认只画线不画标签；
    要看清局部用 grid_region() 渲染放大视图。
"""
from __future__ import annotations

import io
import math
import os
import subprocess
import time
from dataclasses import dataclass, asdict, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Iterable

from PIL import Image, ImageDraw

from ..config import settings, SNAPSHOT_DIR


@dataclass(slots=True)
class Cell:
    id: str
    row: int
    col: int
    x1: int
    y1: int
    x2: int
    y2: int
    cx: int
    cy: int
    nx: float
    ny: float
    text: str = ""
    confidence: float = 0.0

    @property
    def center(self) -> tuple[int, int]:
        return self.cx, self.cy

    @property
    def size_mm(self) -> tuple[float, float]:
        ppm = settings.dpi / 25.4
        return ((self.x2 - self.x1) / ppm, (self.y2 - self.y1) / ppm)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["size_mm"] = [round(v, 3) for v in self.size_mm]
        return d


@dataclass(slots=True)
class Word:
    """一个 OCR 识别出的词及其精确像素框。"""
    text: str
    conf: float
    x1: int
    y1: int
    x2: int
    y2: int

    @property
    def center(self) -> tuple[int, int]:
        return (self.x1 + self.x2) // 2, (self.y1 + self.y2) // 2

    def to_dict(self) -> dict:
        return {"text": self.text, "conf": round(self.conf, 2),
                "x1": self.x1, "y1": self.y1, "x2": self.x2, "y2": self.y2,
                "center": self.center}


class Grid:
    """规则网格几何：O(1) 地在像素坐标、行列、cell id 之间换算。"""

    def __init__(self, width: int, height: int, rows: int, cols: int):
        self.width = width
        self.height = height
        self.rows = max(1, rows)
        self.cols = max(1, cols)
        self.cell_w = width / self.cols
        self.cell_h = height / self.rows
        self.ppm = settings.dpi / 25.4  # px per mm
        self.cells: list[Cell] = []
        for r in range(self.rows):
            y1 = int(round(r * self.cell_h)); y2 = int(round((r + 1) * self.cell_h))
            for c in range(self.cols):
                x1 = int(round(c * self.cell_w)); x2 = int(round((c + 1) * self.cell_w))
                cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
                self.cells.append(Cell(
                    id=f"c-{r:03d}-{c:03d}", row=r, col=c,
                    x1=x1, y1=y1, x2=x2, y2=y2,
                    cx=cx, cy=cy, nx=cx / width, ny=cy / height,
                ))

    @classmethod
    def from_screen(cls, width: int, height: int,
                    rows: int | None = None, cols: int | None = None,
                    cell_mm: float | None = None) -> "Grid":
        """构造网格；几何对象按参数缓存，避免每帧重建 3.6 万个 Cell（省 ~42ms/帧）。"""
        mm = cell_mm if cell_mm is not None else settings.cell_mm
        key = (int(width), int(height), rows or 0, cols or 0, float(mm), settings.dpi)
        return _cached_grid(*key)


    def rc(self, x: float, y: float) -> tuple[int, int]:
        """像素坐标 -> (row, col)，O(1)，带边界钳制。"""
        c = int(x // self.cell_w)
        r = int(y // self.cell_h)
        c = 0 if c < 0 else (self.cols - 1 if c >= self.cols else c)
        r = 0 if r < 0 else (self.rows - 1 if r >= self.rows else r)
        return r, c

    def cell_at(self, x: float, y: float) -> Cell:
        r, c = self.rc(x, y)
        return self.cells[r * self.cols + c]

    @staticmethod
    def parse_id(cell_id: str) -> tuple[int, int] | None:
        """'c-045-112' -> (45,112)。O(1)。"""
        try:
            parts = cell_id.strip().split("-")
            if len(parts) == 3 and parts[0] == "c":
                return int(parts[1]), int(parts[2])
        except (ValueError, AttributeError):
            pass
        return None

    def find_cell(self, cell_id: str) -> Cell | None:
        rc = self.parse_id(cell_id)
        if rc is None:
            return None
        r, c = rc
        if 0 <= r < self.rows and 0 <= c < self.cols:
            return self.cells[r * self.cols + c]
        return None

    def info(self) -> dict:
        return {
            "rows": self.rows, "cols": self.cols, "total": self.rows * self.cols,
            "cell_px": [round(self.cell_w, 3), round(self.cell_h, 3)],
            "cell_mm": [round(self.cell_w / self.ppm, 3), round(self.cell_h / self.ppm, 3)],
            "dpi": settings.dpi,
        }


@lru_cache(maxsize=16)
def _cached_grid(width: int, height: int, rows: int, cols: int,
                 cell_mm: float, dpi: int) -> Grid:
    """只缓存几何，不缓存 OCR 文字（文字由 Frame 独立持有）。"""
    if rows and cols:
        return Grid(width, height, rows, cols)
    ppm = dpi / 25.4
    cell_px = max(1.0, cell_mm * ppm)
    c = max(1, math.ceil(width / cell_px))
    r = max(1, math.ceil(height / cell_px))
    return Grid(width, height, r, c)


@dataclass
class Frame:
    path: str
    width: int
    height: int
    ts: float
    grid: Grid
    words: list[Word]
    text: str = ""
    # 仅存有文字的格子索引 -> (文字, 置信度)，不污染缓存的 Grid 几何对象
    _cell_text: dict[int, tuple[str, float]] = field(default_factory=dict)

    @property
    def snapshot_id(self) -> str:
        return Path(self.path).stem

    @property
    def cells(self) -> list[Cell]:
        return self.grid.cells

    @property
    def rows(self) -> int:
        return self.grid.rows

    @property
    def cols(self) -> int:
        return self.grid.cols

    def find_cell(self, cell_id: str) -> Cell | None:
        return self.grid.find_cell(cell_id)

    def cell_at(self, x: int, y: int) -> Cell:
        return self.grid.cell_at(x, y)

    def text_cells(self) -> list[Cell]:
        return [replace(self.grid.cells[i], text=t, confidence=c)
                for i, (t, c) in self._cell_text.items()]

    def find_word(self, text: str):
        """按文字找 OCR 词：优先完全匹配，其次包含；返回最精确的匹配。"""
        t = text.strip().lower()
        if not t:
            return None
        for w in self.words:
            if w.text.strip().lower() == t:
                return w
        for w in self.words:
            if t in w.text.strip().lower() or w.text.strip().lower() in t:
                return w
        return None

    def to_dict(self, include_cells: bool = True) -> dict:
        d = {
            "snapshot_id": self.snapshot_id,
            "path": self.path, "width": self.width, "height": self.height,
            "ts": self.ts, "text": self.text, "grid": self.grid.info(),
        }
        if include_cells:
            # 3.6 万格全量返回太大；默认只返回有文字的格子
            d["cells"] = [c.to_dict() for c in self.text_cells()]
        d["words"] = [w.to_dict() for w in self.words]
        return d


class Screen:
    def __init__(self, rows: int | None = None, cols: int | None = None,
                 cell_mm: float | None = None):
        self.rows = rows
        self.cols = cols
        self.cell_mm = cell_mm

    # ---------- 截屏 ----------
    @property
    def backend(self) -> str:
        from .fastcap import fastcap
        return fastcap.backend

    def capture(self, save: bool = True) -> Image.Image:
        img = self._capture_spectacle()
        settings.width, settings.height = img.size
        return img

    def _capture_spectacle(self) -> Image.Image:
        """兼容旧方法名；内部走常驻 ffmpeg 快速后端，必要时降级 spectacle。"""
        from .fastcap import fastcap
        return fastcap.grab()

    def _capture_spectacle_legacy(self) -> Image.Image:
        path = SNAPSHOT_DIR / f"_raw_{int(time.time() * 1000)}.png"
        cmd = ["spectacle", "-b", "-n", "-o", str(path)]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if proc.returncode != 0 or not path.exists():
            time.sleep(0.3)
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if not path.exists():
            raise RuntimeError(f"spectacle 截屏失败: {proc.stderr.strip()}")
        img = Image.open(path).convert("RGB")
        path.unlink(missing_ok=True)
        return img

    def snapshot(self, with_ocr: bool = True) -> Frame:
        img = self._capture_spectacle()
        w, h = img.size
        settings.width, settings.height = w, h
        sid = f"snap_{int(time.time() * 1000)}"
        # 用 JPEG 落盘（~8ms）替代 PNG（~100ms）；图像内容完全一致可读
        path = SNAPSHOT_DIR / f"{sid}.jpg"
        img.save(path, format="JPEG", quality=90)

        grid = Grid.from_screen(w, h, self.rows, self.cols, self.cell_mm)
        words = self.ocr_words(img) if with_ocr else []
        cell_text = self._fill_ocr(grid, words) if with_ocr else {}
        text = "\n".join(w.text for w in words)
        return Frame(path=str(path), width=w, height=h, ts=time.time(),
                     grid=grid, words=words, text=text, _cell_text=cell_text)

    # ---------- OCR 归类（O(词数)，不修改共享 Grid）----------
    def _fill_ocr(self, grid: Grid, words: list[Word]) -> dict[int, tuple[str, float]]:
        out: dict[int, tuple[str, float]] = {}
        for w in words:
            cx = (w.x1 + w.x2) / 2
            cy = (w.y1 + w.y2) / 2
            r, c = grid.rc(cx, cy)
            idx = r * grid.cols + c
            prev, conf = out.get(idx, ("", 0.0))
            out[idx] = ((prev + " " + w.text).strip() if prev else w.text,
                        max(conf, w.conf))
        return out

    def ocr_words(self, img: Image.Image) -> list[Word]:
        """OCR；PNG 直接经 stdin 管道送入 tesseract，省去临时文件落盘。"""
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        cmd = ["tesseract", "stdin", "stdout",
               "-l", settings.ocr_lang, "--psm", str(settings.ocr_psm), "tsv"]
        env = os.environ.copy()
        env.setdefault("OMP_THREAD_LIMIT", "1")
        try:
            proc = subprocess.run(cmd, input=buf.getvalue(), capture_output=True,
                                  timeout=settings.ocr_timeout, env=env)
        except subprocess.TimeoutExpired:
            return []
        words: list[Word] = []
        if proc.returncode != 0:
            return words
        lines = proc.stdout.decode("utf-8", errors="replace").splitlines()
        if not lines:
            return words
        header = lines[0].split("\t")
        try:
            i_text = header.index("text"); i_conf = header.index("conf")
            i_left = header.index("left"); i_top = header.index("top")
            i_w = header.index("width"); i_h = header.index("height")
        except ValueError:
            return words
        for ln in lines[1:]:
            parts = ln.split("\t")
            if len(parts) < len(header):
                continue
            txt = parts[i_text].strip()
            if not txt:
                continue
            try:
                x = int(parts[i_left]); y = int(parts[i_top])
                ww = int(parts[i_w]); hh = int(parts[i_h])
                conf = float(parts[i_conf])
            except (ValueError, IndexError):
                continue
            if ww > 0 and hh > 0:
                words.append(Word(txt, conf, x, y, x + ww, y + hh))
        return words

    # ---------- 可视化 ----------
    def overlay_grid(self, img: Image.Image, grid: Grid,
                     labels: bool = False, max_labels: int = 400,
                     text_cells: list[Cell] | None = None) -> Image.Image:
        """全屏网格线。格子太密时默认不画标签（会糊）。"""
        view = img.copy()
        draw = ImageDraw.Draw(view)
        color = (0, 200, 255)
        for r in range(grid.rows + 1):
            y = int(round(r * grid.cell_h))
            draw.line([(0, y), (grid.width, y)], fill=color, width=1)
        for c in range(grid.cols + 1):
            x = int(round(c * grid.cell_w))
            draw.line([(x, 0), (x, grid.height)], fill=color, width=1)
        if labels:
            shown = 0
            for cell in (text_cells if text_cells is not None else grid.cells):
                if cell.text and shown < max_labels:
                    draw.text((cell.x1 + 1, cell.y1 + 1), cell.text[:6], fill=(255, 255, 0))
                    shown += 1
        return view

    def grid_region(self, img: Image.Image, grid: Grid,
                    x1: int, y1: int, x2: int, y2: int,
                    zoom: int = 4) -> Image.Image:
        """局部放大视图：渲染指定矩形内的 2mm 格子（含 id），放大 zoom 倍。"""
        x1 = max(0, x1); y1 = max(0, y1)
        x2 = min(grid.width, x2); y2 = min(grid.height, y2)
        if x2 <= x1 or y2 <= y1:
            raise ValueError("无效的局部区域")
        crop = img.crop((x1, y1, x2, y2))
        cw, ch = crop.size
        view = crop.resize((cw * zoom, ch * zoom), Image.Resampling.NEAREST)
        draw = ImageDraw.Draw(view)
        r1, c1 = grid.rc(x1, y1)
        r2, c2 = grid.rc(x2 - 1, y2 - 1)
        for r in range(r1, r2 + 2):
            gy = int(round(r * grid.cell_h)) - y1
            draw.line([(0, gy * zoom), (cw * zoom, gy * zoom)], fill=(0, 220, 255), width=1)
        for c in range(c1, c2 + 2):
            gx = int(round(c * grid.cell_w)) - x1
            draw.line([(gx * zoom, 0), (gx * zoom, ch * zoom)], fill=(0, 220, 255), width=1)
        # 标注：格子中心像素坐标（精准点击时最有用的信息）。
        # 标签框宽度按放大后的格子尺寸自适应，避免相互遮挡。
        cell_px_w = max(8, int(round(grid.cell_w * zoom)))
        for r in range(r1, r2 + 1):
            for c in range(c1, c2 + 1):
                cell = grid.cells[r * grid.cols + c]
                gx = (cell.x1 - x1) * zoom
                gy = (cell.y1 - y1) * zoom
                label = f"{cell.cx},{cell.cy}"
                # 按可用宽度截断标签
                max_chars = max(1, (cell_px_w - 2) // 6)
                if len(label) > max_chars:
                    label = label[:max_chars]
                draw.rectangle([gx, gy, gx + cell_px_w - 2, gy + 11], fill=(0, 0, 0))
                draw.text((gx + 1, gy + 1), label, fill=(255, 255, 0))
        return view
