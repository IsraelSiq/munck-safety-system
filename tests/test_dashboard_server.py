"""Testes do DashboardServer: path traversal, paginacao e shutdown."""
from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request

import pytest

from munck_safety.config import DashboardConfig, HealthConfig
from munck_safety.dashboard import DashboardServer, EventStore
from munck_safety.models import CameraHealth


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def running_server(tmp_path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "snap.jpg").write_bytes(b"jpeg-bytes")
    (tmp_path / "secret.txt").write_text("conteudo sigiloso")

    store = EventStore(str(tmp_path / "events.db"), retention_days=7)
    cfg = DashboardConfig(enabled=True, host="127.0.0.1", port=_free_port())
    server = DashboardServer(store, cfg, str(artifacts))
    server.start()
    try:
        yield server, cfg, store
    finally:
        server.stop()


def _get(cfg: DashboardConfig, path: str):
    url = f"http://{cfg.host}:{cfg.port}{path}"
    return urllib.request.urlopen(url, timeout=5)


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
    def test_serve_snapshot_valido(self, running_server):
        _, cfg, _ = running_server
        resp = _get(cfg, "/snapshots/snap.jpg")
        assert resp.status == 200
        assert resp.read() == b"jpeg-bytes"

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
