"""Testes do DashboardServer: path traversal, paginacao e shutdown."""
from __future__ import annotations

import socket
import threading
import time
import urllib.error
import urllib.request

import pytest

from munck_safety.config import DashboardConfig
from munck_safety.dashboard import DashboardServer, EventStore
from munck_safety.dashboard.server import _Handler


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


def _get(cfg: DashboardConfig, path: str, *, timeout: float = 5):
    url = f"http://{cfg.host}:{cfg.port}{path}"
    return urllib.request.urlopen(url, timeout=timeout)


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
