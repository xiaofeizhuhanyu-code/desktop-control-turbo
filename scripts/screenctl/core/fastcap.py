"""高速截屏后端：常驻 ffmpeg x11grab 管道（约 10~40ms/帧）。

为什么不用 spectacle：本环境 spectacle 单次截屏 550~820ms，且每帧写 PNG；
常驻 ffmpeg 直接从 X11 抓帧并以 MJPEG 流输出，读取最新完整帧后内存解码，
单帧仅 6~12ms，延迟主要取决于抓帧周期（默认 30fps → ≤33ms）。

降级链：常驻 ffmpeg -> 单次 ffmpeg -> spectacle（保证任何环境都能用）。
"""
from __future__ import annotations

import atexit
import io
import os
import subprocess
import threading
import time

from PIL import Image

from ..config import settings

SOI = b"\xff\xd8"
EOI = b"\xff\xd9"


class FastCapture:
    def __init__(self, display: str | None = None, framerate: int = 30,
                 quality: int = 4):
        self.display = display
        self.framerate = framerate
        self.quality = quality
        self._proc: subprocess.Popen | None = None
        self._reader: threading.Thread | None = None
        self._lock = threading.Lock()
        self._latest: bytes | None = None
        self._latest_ts: float = 0.0
        self._failures = 0
        self._backend = "ffmpeg-live"
        atexit.register(self.close)

    @property
    def backend(self) -> str:
        return self._backend

    def _display(self) -> str:
        return self.display or settings.display or ":1"

    def _start(self) -> bool:
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "x11grab",
            "-video_size", f"{settings.width}x{settings.height}",
            "-framerate", str(self.framerate),
            "-i", self._display(),
            "-f", "image2pipe", "-vcodec", "mjpeg",
            "-q:v", str(self.quality), "-",
        ]
        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                bufsize=1024 * 1024,
            )
        except FileNotFoundError:
            return False
        # 等首帧，确认管道真的能出图（某些 Xwayland 配置 x11grab 会失败）
        deadline = time.time() + 1.2
        first = threading.Event()

        def reader():
            buf = bytearray()
            assert proc.stdout is not None
            while True:
                try:
                    chunk = proc.stdout.read(65536)
                except (OSError, ValueError):
                    break
                if not chunk:
                    break
                buf.extend(chunk)
                while True:
                    s = buf.find(SOI)
                    if s < 0:
                        del buf[:]
                        break
                    if s:
                        del buf[:s]
                    e = buf.find(EOI, 2)
                    if e < 0:
                        break
                    frame = bytes(buf[:e + 2])
                    del buf[:e + 2]
                    with self._lock:
                        self._latest = frame
                        self._latest_ts = time.perf_counter()
                    first.set()

        self._proc = proc
        self._reader = threading.Thread(target=reader, daemon=True, name="fastcap-reader")
        self._reader.start()
        if not first.wait(timeout=1.2):
            self.close()
            return False
        return proc.poll() is None and self._latest is not None

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                if proc.stdout:
                    proc.stdout.close()
            except OSError:
                pass
            try:
                proc.terminate()
                proc.wait(timeout=1)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        self._latest = None
        self._latest_ts = 0.0

    def _grab_live(self) -> Image.Image | None:
        if self._proc is None or self._proc.poll() is not None:
            if not self._start():
                self._failures += 1
                return None
        with self._lock:
            data = self._latest
        if not data:
            return None
        try:
            return Image.open(io.BytesIO(data)).convert("RGB")
        except Exception:
            self.close()
            return None

    def _grab_ffmpeg_once(self) -> Image.Image | None:
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "x11grab", "-video_size", f"{settings.width}x{settings.height}",
            "-i", self._display(), "-frames:v", "1",
            "-f", "image2pipe", "-vcodec", "mjpeg", "-q:v", str(self.quality), "-",
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, timeout=10)
            if proc.returncode == 0 and proc.stdout:
                return Image.open(io.BytesIO(proc.stdout)).convert("RGB")
        except Exception:
            pass
        return None

    def _grab_spectacle(self) -> Image.Image:
        from ..config import SNAPSHOT_DIR
        path = SNAPSHOT_DIR / f"_raw_{int(time.time() * 1000)}.png"
        cmd = ["spectacle", "-b", "-n", "-o", str(path)]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if proc.returncode != 0 or not path.exists():
            time.sleep(0.2)
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if not path.exists():
            raise RuntimeError(f"spectacle 截屏失败: {proc.stderr.strip()}")
        img = Image.open(path).convert("RGB")
        path.unlink(missing_ok=True)
        return img

    def grab(self) -> Image.Image:
        """抓一帧 RGB 图像；自动选择最快可用后端。"""
        backend = settings.capture_backend
        if backend == "spectacle":
            self._backend = "spectacle"
            return self._grab_spectacle()
        if backend == "ffmpeg-once":
            img = self._grab_ffmpeg_once()
            if img is not None:
                self._backend = "ffmpeg-once"
                return img
            self._backend = "spectacle"
            return self._grab_spectacle()
        # auto / ffmpeg-live
        img = self._grab_live()
        if img is not None:
            self._backend = "ffmpeg-live"
            return img
        img = self._grab_ffmpeg_once()
        if img is not None:
            self._backend = "ffmpeg-once"
            return img
        self._backend = "spectacle"
        return self._grab_spectacle()


fastcap = FastCapture()
