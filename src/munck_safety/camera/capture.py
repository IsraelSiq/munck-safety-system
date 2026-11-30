"""
Captura de frames de uma câmera com reconexão automática.

Cada câmera roda em sua própria thread. Falhas nunca são silenciadas.
"""
from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from os.path import isfile
from urllib.parse import urlsplit

import cv2

from munck_safety.config import CameraConfig
from munck_safety.logging_cfg import get_logger
from munck_safety.models import BGRFrame, CameraHealth

log = get_logger(__name__)

HealthCallback = Callable[[CameraHealth], None]


@dataclass(slots=True)
class Frame:
    camera_id: str
    image: BGRFrame
    timestamp: float


class CameraCapture:
    """Captura contínua de uma câmera em thread dedicada com reconexão automática."""

    def __init__(
        self,
        cfg: CameraConfig,
        on_health_change: HealthCallback | None = None,
        max_queue: int = 4,
        *,
        frame_ready: threading.Event | None = None,
    ) -> None:
        self.cfg = cfg
        self._on_health = on_health_change
        self._frame_ready = frame_ready
        self._queue: queue.Queue[Frame] = queue.Queue(maxsize=max_queue)
        self._stop_event = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name=f"cam-{cfg.camera_id}", daemon=True
        )
        self._health = CameraHealth(
            camera_id=cfg.camera_id, online=False, last_frame_ts=0.0
        )
        self._health_lock = threading.Lock()
        self._finished = False

    def start(self) -> None:
        self._thread.start()
        log.info("camera_thread_started", camera_id=self.cfg.camera_id)

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread.ident is not None:
            self._thread.join(timeout=5.0)
        log.info("camera_thread_stopped", camera_id=self.cfg.camera_id)

    def get_frame(self, timeout: float = 1.0) -> Frame | None:
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            return None

    @property
    def health(self) -> CameraHealth:
        return self._health

    @property
    def finished(self) -> bool:
        with self._health_lock:
            return self._finished

    def mark_frame_consumed(self, timestamp: float) -> None:
        """Atualiza timestamp do frame e só marca online se a captura não encerrou."""
        now = time.monotonic()
        with self._health_lock:
            if self._finished:
                return
            self._health.last_frame_ts = max(self._health.last_frame_ts, timestamp, now)
            self._health.online = True

    def _run(self) -> None:
        source = self._parse_source(self.cfg.source)
        while not self._stop_event.is_set():
            cap = self._open(source)
            if cap is None:
                self._mark_offline()
                self._wait_reconnect()
                continue
            self._mark_online()
            finite_file = isinstance(source, str) and isfile(source)
            eof, read_any_frame = self._capture_loop(cap, finite_file=finite_file)
            cap.release()
            if eof:
                if finite_file and self.cfg.loop and not self._stop_event.is_set():
                    if not read_any_frame:
                        log.warning("video_loop_empty", camera_id=self.cfg.camera_id)
                        self._mark_offline()
                        self._wait_reconnect()
                        continue
                    log.info("video_loop_restart", camera_id=self.cfg.camera_id)
                    continue
                if finite_file:
                    log.info("video_finished", camera_id=self.cfg.camera_id)
                    self._mark_offline(finished=True)
                    return
            if not self._stop_event.is_set():
                log.warning("stream_lost", camera_id=self.cfg.camera_id)
                self._mark_offline()
                self._wait_reconnect()

    def _capture_loop(
        self, cap: cv2.VideoCapture, *, finite_file: bool = False
    ) -> tuple[bool, bool]:
        """Le frames ate falhar/parar. Retorna (eof, leu_algum_frame)."""
        failures = 0
        read_any_frame = False
        while not self._stop_event.is_set():
            ok, frame = cap.read()
            if not ok or frame is None:
                if self._at_eof(cap):
                    return True, read_any_frame
                failures += 1
                self._health.consecutive_failures = failures
                if failures >= self.cfg.max_failures:
                    return False, read_any_frame
                time.sleep(0.05)
                continue
            read_any_frame = True
            failures = 0
            now = time.monotonic()
            with self._health_lock:
                self._health.consecutive_failures = 0
                self._health.last_frame_ts = now
            f = Frame(camera_id=self.cfg.camera_id, image=frame, timestamp=now)
            if finite_file:
                while not self._stop_event.is_set():
                    try:
                        self._queue.put(f, timeout=0.1)
                    except queue.Full:
                        with self._health_lock:
                            self._health.last_frame_ts = time.monotonic()
                        continue
                    if self._frame_ready is not None:
                        self._frame_ready.set()
                    break
                continue
            if self._queue.full():
                with suppress(queue.Empty):
                    self._queue.get_nowait()
            self._queue.put_nowait(f)
            if self._frame_ready is not None:
                self._frame_ready.set()
        return False, read_any_frame

    @staticmethod
    def _at_eof(cap: cv2.VideoCapture) -> bool:
        """True quando a fonte e um arquivo finito que chegou ao ultimo frame."""
        try:
            total = cap.get(cv2.CAP_PROP_FRAME_COUNT)
            pos = cap.get(cv2.CAP_PROP_POS_FRAMES)
        except Exception:
            return False
        return bool(total and total > 0 and pos >= total)

    def _open(self, source: int | str) -> cv2.VideoCapture | None:
        cap = cv2.VideoCapture(source)
        if not cap.isOpened():
            # Nunca registrar a fonte bruta: URLs RTSP podem conter credenciais.
            log.warning("camera_open_failed", camera_id=self.cfg.camera_id,
                        source_kind=_source_kind(source))
            return None
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.cfg.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.cfg.height)
        cap.set(cv2.CAP_PROP_FPS, self.cfg.fps)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 2)
        return cap

    def _mark_online(self) -> None:
        with self._health_lock:
            if self._finished:
                return
            was_online = self._health.online
            self._health.online = True
            self._health.consecutive_failures = 0
            if not was_online:
                self._health.online_since = time.monotonic()
        if not was_online:
            log.info("camera_online", camera_id=self.cfg.camera_id)
            if self._on_health:
                self._on_health(self._health)

    def _mark_offline(self, *, finished: bool = False) -> None:
        with self._health_lock:
            if finished:
                self._finished = True
            was_online = self._health.online
            self._health.online = False
        if was_online:
            log.error("camera_offline", camera_id=self.cfg.camera_id)
            if self._on_health:
                self._on_health(self._health)

    def _wait_reconnect(self) -> None:
        self._stop_event.wait(timeout=self.cfg.reconnect_delay_s)

    @staticmethod
    def _parse_source(source: str) -> int | str:
        try:
            return int(source)
        except ValueError:
            return source


def _source_kind(source: int | str) -> str:
    """Classifica a fonte para diagnóstico sem expor caminho, URL ou credenciais."""
    if isinstance(source, int):
        return "device"
    try:
        scheme = urlsplit(source).scheme.lower()
    except ValueError:
        return "unknown"
    if len(scheme) > 1:
        return f"url:{scheme}"
    return "file"
