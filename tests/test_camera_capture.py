import time
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import cv2
import numpy as np
import pytest

from munck_safety.camera import CameraCapture
from munck_safety.config import CameraConfig
from munck_safety.models import EventKind
from munck_safety.rules import RulesEngine
from tests.conftest import make_detection

FRAME_COUNT = 225


def write_numbered_clip(path: Path) -> None:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 15, (64, 32))
    assert writer.isOpened()
    try:
        for number in range(FRAME_COUNT):
            image = np.zeros((32, 64, 3), dtype=np.uint8)
            for bit in range(8):
                if number & (1 << bit):
                    image[:, bit * 8:(bit + 1) * 8] = 255
            writer.write(image)
    finally:
        writer.release()


def frame_number(image: np.ndarray) -> int:
    return sum(1 << bit for bit in range(8) if image[16, bit * 8 + 4, 0] > 127)


@pytest.fixture
def numbered_clip(tmp_path):
    path = tmp_path / "numbered.avi"
    write_numbered_clip(path)
    return path


@pytest.fixture
def slow_frames(numbered_clip):
    capture = CameraCapture(CameraConfig(camera_id="cam_a", source=str(numbered_clip)))
    capture.start()

    def consume():
        while (frame := capture.get_frame(timeout=0.5)) is not None:
            yield frame
            time.sleep(0.01)
        capture._thread.join(timeout=1)
        assert not capture._thread.is_alive()

    try:
        yield consume()
    finally:
        capture.stop()


def test_finite_video_delivers_every_frame_in_order(slow_frames):
    numbers = [frame_number(frame.image) for frame in slow_frames]
    assert numbers == list(range(FRAME_COUNT)), f"Delivered {len(numbers)}/{FRAME_COUNT}: {numbers}"


def test_finite_video_preserves_intrusion_entry_and_exit(slow_frames, rules_cfg, zone_cfg):
    events = []
    engine = RulesEngine(rules_cfg, [zone_cfg], on_event=events.append)
    engine.operation_active = True

    for frame in slow_frames:
        inside = 30 <= frame_number(frame.image) < 60
        detections = [make_detection(foot_x=0.5 if inside else 0.05)]
        engine.process(detections, frame.camera_id, frame=frame.image)

    transitions = [
        event.kind for event in events
        if event.kind in (EventKind.INTRUSION_START, EventKind.INTRUSION_END)
    ]
    assert transitions == [EventKind.INTRUSION_START, EventKind.INTRUSION_END]


@pytest.mark.parametrize("source", ["0", "rtsp://camera.example/video"])
def test_live_source_drops_oldest_frames_without_waiting(source, monkeypatch):
    frames = [np.full((1, 1, 3), index, dtype=np.uint8) for index in range(5)]
    cap = Mock()
    cap.read.side_effect = [(True, frame) for frame in frames] + [(False, None)]
    cap.get.return_value = 0
    capture = CameraCapture(CameraConfig(camera_id="cam_a", source=source, max_failures=1),
                            max_queue=2)
    monkeypatch.setattr(capture, "_open", Mock(return_value=cap))
    monkeypatch.setattr(capture, "_wait_reconnect", capture._stop_event.set)

    capture.start()
    try:
        capture._thread.join(timeout=1)
        assert not capture._thread.is_alive()
        latest = [capture.get_frame(timeout=0), capture.get_frame(timeout=0)]
        assert [int(frame.image[0, 0, 0]) for frame in latest] == [3, 4]
        assert capture.get_frame(timeout=0) is None
        cap.release.assert_called_once()
    finally:
        capture.stop()


def test_finite_video_can_stop_with_a_full_queue(numbered_clip, monkeypatch):
    third_read = Event()
    opened = cv2.VideoCapture(str(numbered_clip))
    cap = Mock(wraps=opened)

    def read():
        if cap.read.call_count == 3:
            third_read.set()
        return opened.read()

    cap.read.side_effect = read
    capture = CameraCapture(CameraConfig(camera_id="cam_a", source=str(numbered_clip)),
                            max_queue=2)
    monkeypatch.setattr(capture, "_open", Mock(return_value=cap))

    capture.start()
    try:
        assert third_read.wait(timeout=1)
    finally:
        capture.stop()
    assert not capture._thread.is_alive()
    cap.release.assert_called_once()


def _write_short_clip(path: Path, count: int = 5) -> None:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 15, (64, 32))
    assert writer.isOpened()
    try:
        for number in range(count):
            image = np.zeros((32, 64, 3), dtype=np.uint8)
            for bit in range(8):
                if number & (1 << bit):
                    image[:, bit * 8:(bit + 1) * 8] = 255
            writer.write(image)
    finally:
        writer.release()


def test_finite_video_without_loop_notifies_offline_on_eof(tmp_path):
    clip = tmp_path / "short.avi"
    _write_short_clip(clip, count=4)
    transitions: list[bool] = []
    capture = CameraCapture(
        CameraConfig(camera_id="cam_eof", source=str(clip), loop=False),
        on_health_change=lambda h: transitions.append(h.online),
    )
    capture.start()
    try:
        frames = []
        while (frame := capture.get_frame(timeout=0.5)) is not None:
            frames.append(frame_number(frame.image))
        capture._thread.join(timeout=2)
    finally:
        capture.stop()

    assert frames == [0, 1, 2, 3]
    assert transitions == [True, False]
    assert capture.health.online is False


def test_finite_video_with_loop_restarts_from_first_frame(tmp_path):
    clip = tmp_path / "loop.avi"
    _write_short_clip(clip, count=4)
    transitions: list[bool] = []
    capture = CameraCapture(
        CameraConfig(camera_id="cam_loop", source=str(clip), loop=True),
        on_health_change=lambda h: transitions.append(h.online),
    )
    capture.start()
    try:
        seen: list[int] = []
        while len(seen) < 9:
            frame = capture.get_frame(timeout=2.0)
            assert frame is not None
            seen.append(frame_number(frame.image))
    finally:
        capture.stop()

    assert seen == [0, 1, 2, 3, 0, 1, 2, 3, 0]
    assert transitions == [True]


@pytest.mark.parametrize("source", ["0", "rtsp://camera.example/video"])
def test_loop_is_ignored_for_non_file_sources(source, monkeypatch):
    cap = Mock()
    cap.read.return_value = (False, None)
    cap.get.return_value = 10
    transitions: list[bool] = []
    waits = 0

    capture = CameraCapture(
        CameraConfig(camera_id="cam_live", source=source, loop=True),
        on_health_change=lambda h: transitions.append(h.online),
    )

    def wait_once() -> None:
        nonlocal waits
        waits += 1
        capture._stop_event.set()

    monkeypatch.setattr(capture, "_open", Mock(return_value=cap))
    monkeypatch.setattr(capture, "_wait_reconnect", wait_once)

    capture.start()
    try:
        capture._thread.join(timeout=2)
    finally:
        capture.stop()

    assert waits == 1
    assert transitions == [True, False]
    assert capture.health.online is False


def test_loop_waits_reconnect_when_reopened_file_yields_no_frames(tmp_path, monkeypatch):
    clip = tmp_path / "empty_reopen.avi"
    clip.write_bytes(b"placeholder")
    cap = Mock()
    cap.read.return_value = (False, None)
    cap.get.return_value = 5
    transitions: list[bool] = []
    waits = 0

    capture = CameraCapture(
        CameraConfig(camera_id="cam_empty", source=str(clip), loop=True),
        on_health_change=lambda h: transitions.append(h.online),
    )

    def wait_once() -> None:
        nonlocal waits
        waits += 1
        capture._stop_event.set()

    monkeypatch.setattr(capture, "_open", Mock(return_value=cap))
    monkeypatch.setattr(capture, "_wait_reconnect", wait_once)

    capture.start()
    try:
        capture._thread.join(timeout=2)
    finally:
        capture.stop()

    assert waits == 1
    assert transitions == [True, False]
    assert capture.health.online is False


def test_concurrent_mark_frame_consumed_cannot_override_eof_offline():
    import threading

    for _ in range(50):
        capture = CameraCapture(CameraConfig(camera_id="cam_race", source="video.mp4"))
        capture._mark_online()
        barrier = threading.Barrier(2)

        def finish_eof(b=barrier, c=capture) -> None:
            b.wait()
            c._mark_offline(finished=True)

        def consume(b=barrier, c=capture) -> None:
            b.wait()
            c.mark_frame_consumed(time.monotonic())

        t1 = threading.Thread(target=finish_eof)
        t2 = threading.Thread(target=consume)
        t1.start()
        t2.start()
        t1.join(timeout=2)
        t2.join(timeout=2)

        assert capture.finished is True
        assert capture.health.online is False


def test_mark_frame_consumed_never_moves_last_frame_ts_backwards():
    capture = CameraCapture(CameraConfig(camera_id="cam_bp", source="video.mp4"))
    capture._mark_online()
    before = time.monotonic()
    capture.mark_frame_consumed(before - 10.0)
    assert capture.health.last_frame_ts >= before
    assert capture.health.online is True


def test_mark_frame_consumed_does_not_resurrect_disconnected_camera():
    capture = CameraCapture(CameraConfig(camera_id="cam_rtsp", source="rtsp://cam/stream"))
    capture._mark_online()
    old_ts = time.monotonic()
    capture._mark_offline(finished=False)
    capture.mark_frame_consumed(old_ts)
    assert capture.health.online is False


def test_capture_loop_restores_online_when_frames_resume_on_same_connection(tmp_path):
    clip = tmp_path / "resume.avi"
    _write_short_clip(clip, count=5)
    capture = CameraCapture(CameraConfig(camera_id="cam_resume", source=str(clip), loop=True))
    capture.start()
    try:
        assert capture.get_frame(timeout=3.0) is not None
        # Simula HealthMonitor marcando offline sem derrubar a conexão OpenCV
        with capture._health_lock:
            capture._health.online = False
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not capture.health.online:
            capture.get_frame(timeout=0.1)
        assert capture.health.online is True
    finally:
        capture.stop()


def test_finite_file_backpressure_does_not_forge_fresh_timestamp(tmp_path):
    clip = tmp_path / "bp.avi"
    _write_short_clip(clip, count=6)
    capture = CameraCapture(
        CameraConfig(camera_id="cam_bp2", source=str(clip), loop=True),
        max_queue=1,
    )
    capture.start()
    try:
        # Wait until queue fills and capture thread blocks on queue.Full (stalled consumer).
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and capture._queue.qsize() < 1:
            time.sleep(0.02)
        time.sleep(0.05)
        t1 = capture.health.last_frame_ts
        time.sleep(0.25)
        t2 = capture.health.last_frame_ts
        assert t1 > 0
        assert t2 == t1
    finally:
        capture.stop()
