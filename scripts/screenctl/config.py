"""全局配置与路径。所有路径都相对于本包目录，便于整体搬迁。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parent
_ASSETS = PKG_DIR / "assets"
_TESSDATA = _ASSETS / "tessdata"
if _TESSDATA.exists():
    # 让 tesseract 找到随包附带的多语言模型（系统目录可能缺语言包）
    # 用直接赋值而非 setdefault，确保子进程继承正确的语言包路径。
    os.environ["TESSDATA_PREFIX"] = str(_TESSDATA)
SNAPSHOT_DIR = PKG_DIR / "snapshots"
LOG_DIR = PKG_DIR / "logs"
DB_PATH = PKG_DIR / "store" / "screenctl.db"

for _d in (SNAPSHOT_DIR, LOG_DIR, DB_PATH.parent):
    _d.mkdir(parents=True, exist_ok=True)


@dataclass
class Settings:
    display: str = field(default_factory=lambda: os.environ.get("DISPLAY", ":1"))
    # 截屏后端：auto = 常驻 ffmpeg x11grab（~10-40ms/帧）-> 单次 ffmpeg -> spectacle。
    # 可选 ffmpeg-live / ffmpeg-once / spectacle；SCREENCTL_CAPTURE 可覆盖。
    capture_backend: str = field(default_factory=lambda: os.environ.get("SCREENCTL_CAPTURE", "auto"))
    capture_fps: int = 30
    # 屏幕物理分辨率（首次抓帧时会被实际尺寸覆盖）。
    width: int = 1920
    height: int = 1080

    # 网格：把屏幕切成物理尺寸约 cell_mm 见方的“小区块”（类比安卓布局边界）。
    # 默认 2mm/格；屏幕 DPI 用于把毫米换算成像素。
    cell_mm: float = 2.0
    dpi: int = 96
    # 若显式指定 grid_rows/grid_cols（>0），则忽略 cell_mm 用固定网格（兼容旧调用/测试）。
    grid_rows: int = 0
    grid_cols: int = 0

    # 输入行为（Turbo 预设：去掉一切非必要等待，长按/拖拽的时长仍由参数显式控制）
    fail_safe_corner: tuple[int, int] = (0, 0)   # 鼠标移到此角落 -> 中止
    fail_safe_enabled: bool = True
    default_move_duration: float = 0.0
    default_click_delay: float = 0.012
    default_double_click_interval: float = 0.06
    default_drag_duration: float = 0.20
    key_delay: float = 0.004
    hotkey_delay: float = 0.004
    scroll_delay: float = 0.004

    # 帧缓存：click_text/describe 在此年龄内的帧直接复用，避免重复截屏+OCR
    frame_max_age: float = 1.0

    # OCR
    ocr_lang: str = "chi_sim+eng"                # 中英双语；语言包随包附带
    ocr_psm: int = 11  # 稀疏文本模式，适合 UI 界面散落文字
    ocr_timeout: int = 30

    # 实时监控
    live_interval: float = 0.2
    live_ocr_interval: float = 2.0
    live_signature_size: int = 4  # 每格 4x4 量化采样，比逐格 dhash 快 ~15 倍

    # SQLite 高速模式（WAL + synchronous=NORMAL）
    db_fast: bool = True

    # 本机 HTTP API
    api_host: str = "127.0.0.1"
    api_port: int = 8765
    api_token: str = field(default_factory=lambda: os.environ.get("SCREENCTL_TOKEN", "local-dev-token"))
    # 显式开启后，CLI 在无常驻服务时可自动拉起（默认关闭，避免隐藏常驻）
    daemon_autostart: bool = field(default_factory=lambda: os.environ.get("SCREENCTL_AUTOSTART", "0") == "1")

    # 视觉模型（复杂场景）：默认关闭，可选接入。
    vision_enabled: bool = False
    vision_endpoint: str = ""
    vision_api_key: str = field(default_factory=lambda: os.environ.get("OPENAI_API_KEY", ""))
    vision_model: str = "gpt-4o-mini"


settings = Settings()
