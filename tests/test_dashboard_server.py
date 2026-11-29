"""Testes do DashboardServer: path traversal, paginacao e shutdown."""
from __future__ import annotations

import json
import socket
import threading
import time
import urllib.error
import urllib.request

import cv2
import numpy as np
import pytest
from structlog.testing import capture_logs

from munck_safety.alarm import AlarmManager
from munck_safety.config import AlarmConfig, DashboardConfig, HealthConfig
from munck_safety.dashboard import DashboardServer, EventStore
from munck_safety.dashboard import server as dashboard_server
from munck_safety.dashboard.server import _Handler
from munck_safety.models import CameraHealth, EventKind, SafetyEvent, Severity


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def running_server(tmp_path):
    artifacts = tmp_path / "artifacts"
    (artifacts / "snapshots").mkdir(parents=True)
    (artifacts / "snapshots" / "snapshot_valido.jpg").write_bytes(b"\xff\xd8\xffjpeg-bytes")
    (tmp_path / "secret.txt").write_text("conteudo sigiloso")

    store = EventStore(str(tmp_path / "events.db"), retention_days=7)
    cfg = DashboardConfig(enabled=True, host="127.0.0.1", port=_free_port())
    server = DashboardServer(store, cfg, str(artifacts))
    server.start()
    try:
        yield server, cfg, store
    finally:
        server.stop()


def _get(cfg: DashboardConfig, path: str, *, timeout: float = 5):
    url = f"http://{cfg.host}:{cfg.port}{path}"
    return urllib.request.urlopen(url, timeout=timeout)


@pytest.fixture
def snapshot_event(tmp_path, running_server, monkeypatch):
    _, cfg, store = running_server
    artifacts = tmp_path / "artifacts"
    monkeypatch.setattr(AlarmManager, "_init_sound", lambda self: "beep")
    monkeypatch.setattr(AlarmManager, "_play_alarm", lambda self: None)
    alarm = AlarmManager(AlarmConfig(artifacts_dir=str(artifacts)), store)
    event = SafetyEvent(
        kind=EventKind.INTRUSION_START,
        severity=Severity.CRITICAL,
        camera_id="cam_a",
        track_id=1,
        zone_id="z1",
        message="Intrusão",
        frame=np.zeros((4, 4, 3), dtype=np.uint8),
    )
    return alarm, event, cfg, store, artifacts


def test_summary_ignores_cached_frames_from_unconfigured_cameras(running_server):
    server, cfg, _ = running_server
    server.push_frame("unconfigured", b"cached-frame")
    with _get(cfg, "/api/summary") as response:
        assert json.load(response)["cameras"] == []


def test_summary_tracks_camera_health_and_keeps_last_frame(tmp_path):
    store = EventStore(str(tmp_path / "events.db"), retention_days=7)
    cfg = DashboardConfig(host="127.0.0.1", port=_free_port())
    health_cfg = HealthConfig()
    never_started = CameraHealth(camera_id="never", online=False, last_frame_ts=0.0)
    camera = CameraHealth(camera_id="clip", online=True, last_frame_ts=0.0)
    server = DashboardServer(
        store, cfg, camera_healths={"never": never_started, "clip": camera},
        health_cfg=health_cfg,
    )
    server.start()
    try:
        def assert_summary(online, has_frame):
            with _get(cfg, "/api/summary") as response:
                summary = json.load(response)
            assert summary["cameras"] == ["never", "clip"]
            assert summary["cameras_online"] == int(online)
            assert summary["camera_status"] == {
                "never": {"online": False, "has_frame": False},
                "clip": {"online": online, "has_frame": has_frame},
            }

        assert_summary(False, False)

        camera.last_frame_ts = time.monotonic()
        server.push_frame("clip", b"last-frame")
        assert_summary(True, True)

        camera.last_frame_ts -= health_cfg.camera_timeout_s + 1
        assert_summary(False, True)
        with _get(cfg, "/camera/clip/stream") as response:
            part = b"--frame\r\nContent-Type: image/jpeg\r\n\r\nlast-frame\r\n"
            assert response.read(len(part)) == part

        camera.last_frame_ts = time.monotonic()
        server.push_frame("clip", b"new-frame")
        assert_summary(True, True)
    finally:
        server.stop()


class TestSnapshotServing:
    def test_gravacao_falha_preserva_evento_sem_snapshot(self, snapshot_event, monkeypatch):
        alarm, event, _, store, _ = snapshot_event
        monkeypatch.setattr(cv2, "imencode", lambda ext, frame: (False, None))

        with capture_logs() as logs:
            alarm.handle(event)

        item, = store.query()["items"]
        assert item["kind"] == event.kind.value
        assert item["snapshot"] is None
        assert ("snapshot_error", "warning") in {
            (log["event"], log["log_level"]) for log in logs
        }
        assert all(log["event"] != "snapshot_saved" for log in logs)

    def test_gravacao_bem_sucedida_serve_snapshot_do_evento(self, snapshot_event):
        alarm, event, cfg, store, artifacts = snapshot_event
        alarm.handle(event)

        item, = store.query()["items"]
        name = item["snapshot"]
        assert name
        snapshot = artifacts / "snapshots" / name
        assert snapshot.is_file()
        with _get(cfg, f"/snapshots/{name}") as resp:
            assert resp.status == 200
            assert resp.headers.get_content_type() == "image/jpeg"
            assert resp.read() == snapshot.read_bytes()

    def test_serve_snapshot_valido(self, running_server):
        _, cfg, store = running_server
        store.save(SafetyEvent(
            kind=EventKind.INTRUSION_START, severity=Severity.CRITICAL,
            camera_id="cam_a", track_id=1, zone_id="z1", message="m",
        ), snapshot_path="snapshot_valido.jpg")
        resp = _get(cfg, "/snapshots/snapshot_valido.jpg")
        assert resp.status == 200
        assert resp.read() == b"\xff\xd8\xffjpeg-bytes"

    def test_path_traversal_rejeitado(self, running_server):
        _, cfg, _ = running_server
        with pytest.raises(urllib.error.HTTPError) as exc:
            _get(cfg, "/snapshots/..%2Fsecret.txt")
        assert exc.value.code == 404

    def test_path_traversal_absoluto_rejeitado(self, running_server):
        _, cfg, _ = running_server
        with pytest.raises(urllib.error.HTTPError) as exc:
            _get(cfg, "/snapshots/../../../../etc/passwd")
        assert exc.value.code == 404


class TestPaginacao:
    def test_page_size_gigante_e_limitado(self, running_server):
        import json

        _, cfg, _ = running_server
        resp = _get(cfg, "/api/events?page_size=10000000")
        data = json.loads(resp.read())
        assert data["page_size"] <= 500

    def test_page_invalida_nao_quebra(self, running_server):
        import json

        _, cfg, _ = running_server
        resp = _get(cfg, "/api/events?page=abc&page_size=-5")
        data = json.loads(resp.read())
        assert data["page"] >= 1
        assert data["page_size"] >= 1


def test_sse_replay_to_live_handoff(running_server, monkeypatch):
    server, cfg, store = running_server
    broker = dashboard_server.SSEBroker()
    monkeypatch.setattr(dashboard_server, "sse_broker", broker)
    query = store.query
    subscribe = broker.subscribe
    replay_read = threading.Event()
    resume_replay = threading.Event()
    subscribed = threading.Event()

    def publish(message):
        event = SafetyEvent(
            kind=EventKind.INTRUSION_START,
            severity=Severity.CRITICAL,
            camera_id="cam_a",
            track_id=1,
            zone_id="z1",
            message=message,
        )
        event_id = store.save(event)
        server.push_event({"id": event_id, "kind": event.kind.value, "message": message})

    def pause_replay(**kwargs):
        publish("overlap")
        result = query(**kwargs)
        replay_read.set()
        if not resume_replay.wait(timeout=5):
            raise TimeoutError("replay did not resume")
        return result

    def track_subscribe():
        client = subscribe()
        subscribed.set()
        return client

    monkeypatch.setattr(store, "query", pause_replay)
    monkeypatch.setattr(broker, "subscribe", track_subscribe)
    publish("before")

    with _get(cfg, "/events/stream") as stream:
        try:
            assert replay_read.wait(timeout=5)
            publish("in-gap")
        finally:
            resume_replay.set()

        def read_event():
            for line in stream:
                if not line.startswith(b"data: "):
                    continue
                data = json.loads(line[6:])
                if data:
                    return data
            pytest.fail("SSE stream closed before the next event")

        events = [read_event(), read_event()]
        assert subscribed.wait(timeout=5)
        publish("after")
        while events[-1]["message"] != "after":
            events.append(read_event())

    assert [(data["message"], data.get("is_replay", False)) for data in events] == [
        ("before", True),
        ("overlap", True),
        ("in-gap", False),
        ("after", False),
    ]


class TestShutdown:
    def test_stop_libera_a_porta(self, tmp_path):
        artifacts = tmp_path / "artifacts"
        artifacts.mkdir()
        store = EventStore(str(tmp_path / "events.db"), retention_days=7)
        cfg = DashboardConfig(enabled=True, host="127.0.0.1", port=_free_port())

        first = DashboardServer(store, cfg, str(artifacts))
        first.start()
        first.stop()

        second = DashboardServer(store, cfg, str(artifacts))
        second.start()  # nao deve levantar "Address already in use"
        try:
            assert _get(cfg, "/api/summary").status == 200
        finally:
            second.stop()


def _read_mjpeg_headers(response) -> None:
    assert response.readline() == b"--frame\r\n"
    assert response.readline() == b"Content-Type: image/jpeg\r\n"
    assert response.readline() == b"\r\n"


def _read_mjpeg_frame(response, jpeg: bytes) -> None:
    assert response.read(len(jpeg)) == jpeg
    assert response.readline() == b"\r\n"
    _read_mjpeg_headers(response)


class TestMjpeg:
    def test_sends_each_new_frame_once_to_each_client(self, running_server):
        server, cfg, _ = running_server
        server.push_frame("live", b"first")
        with (
            _get(cfg, "/camera/live/stream", timeout=0.5) as first,
            _get(cfg, "/camera/live/stream", timeout=0.5) as second,
        ):
            for response in (first, second):
                _read_mjpeg_headers(response)
                _read_mjpeg_frame(response, b"first")

            for jpeg in (b"second", b"second", b"third"):
                server.push_frame("live", jpeg)
                for response in (first, second):
                    _read_mjpeg_frame(response, jpeg)

            for response in (first, second):
                with pytest.raises(TimeoutError):
                    response.read(1)

    def test_slow_reader_stays_connected(self, running_server, monkeypatch):
        server, cfg, _ = running_server
        setup = _Handler.setup
        stream = _Handler._stream_mjpeg
        exited = threading.Event()

        def setup_with_small_send_buffer(handler):
            setup(handler)
            handler.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 16384)

        def tracked_stream(handler, camera_id):
            try:
                stream(handler, camera_id)
            finally:
                exited.set()

        monkeypatch.setattr(_Handler, "setup", setup_with_small_send_buffer)
        monkeypatch.setattr(_Handler, "_stream_mjpeg", tracked_stream)
        jpeg = b"x" * (2 * 1024 * 1024)
        with _get(cfg, "/camera/slow/stream", timeout=5) as response:
            server.push_frame("slow", jpeg)
            _read_mjpeg_headers(response)
            time.sleep(1.25)
            _read_mjpeg_frame(response, jpeg)
            server.push_frame("slow", b"next")
            _read_mjpeg_frame(response, b"next")
            server.push_frame("slow", jpeg)
            assert response.read(1) == b"x"
            server.stop()
            assert exited.wait(0.5)

    @pytest.mark.parametrize("jpeg", [b"last", None])
    def test_idle_disconnect_exits_handler(self, running_server, monkeypatch, jpeg):
        server, cfg, _ = running_server
        exited = threading.Event()
        stream = _Handler._stream_mjpeg

        def tracked_stream(handler, camera_id):
            try:
                stream(handler, camera_id)
            finally:
                exited.set()

        monkeypatch.setattr(_Handler, "_stream_mjpeg", tracked_stream)
        path = "/camera/no-first-frame/stream"
        if jpeg is not None:
            server.push_frame("idle", jpeg)
            path = "/camera/idle/stream"
        with _get(cfg, path, timeout=0.5) as response:
            if jpeg is not None:
                _read_mjpeg_headers(response)
                _read_mjpeg_frame(response, jpeg)
        assert exited.wait(1.5)

    def test_stop_closes_stream_waiting_for_first_frame(self, running_server):
        server, cfg, _ = running_server
        with _get(cfg, "/camera/no-frame/stream", timeout=1) as response:
            server.stop()
            assert response.read() == b""
