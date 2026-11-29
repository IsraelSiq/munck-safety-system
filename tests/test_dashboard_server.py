"""Testes do DashboardServer: path traversal, paginacao e shutdown."""
from __future__ import annotations

import json
import socket
import threading
import urllib.error
import urllib.request

import cv2
import numpy as np
import pytest
from structlog.testing import capture_logs

from munck_safety.alarm import AlarmManager
from munck_safety.config import AlarmConfig, DashboardConfig
from munck_safety.dashboard import DashboardServer, EventStore
from munck_safety.dashboard import server as dashboard_server
from munck_safety.models import EventKind, SafetyEvent, Severity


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


class TestSnapshotServing:
    def test_gravacao_falha_preserva_evento_sem_snapshot(self, snapshot_event, monkeypatch):
        alarm, event, _, store, _ = snapshot_event
        monkeypatch.setattr(cv2, "imwrite", lambda path, frame: False)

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
        snapshot = artifacts / name
        assert snapshot.is_file()
        with _get(cfg, f"/snapshots/{name}") as resp:
            assert resp.status == 200
            assert resp.headers.get_content_type() == "image/jpeg"
            assert resp.read() == snapshot.read_bytes()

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
