"""Testes do DashboardServer: path traversal, paginacao e shutdown."""
from __future__ import annotations

import http.client
import json
import shutil
import socket
import subprocess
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
    artifacts.mkdir(mode=0o700)
    (artifacts / "snapshots").mkdir(mode=0o700)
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

    def test_stop_encerra_stream_sse_imediatamente(self, running_server):
        server, cfg, _ = running_server
        ping_thread = server._ping_thread
        assert ping_thread is not None and ping_thread.is_alive()
        with _get(cfg, "/events/stream", timeout=2) as stream:
            server.stop()
            assert stream.read() == b""
        assert not ping_thread.is_alive()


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


def _post_operation(
    cfg: DashboardConfig,
    body: bytes,
    *,
    headers: dict[str, str] | None = None,
) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection(cfg.host, cfg.port, timeout=5)
    req_headers = {"Content-Type": "application/json"}
    if headers:
        req_headers.update(headers)
    conn.request("POST", "/api/operation", body=body, headers=req_headers)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp.status, data


class TestOperationControl:
    def test_summary_and_toggle_endpoint(self, tmp_path):
        store = EventStore(str(tmp_path / "events.db"), retention_days=7)
        cfg = DashboardConfig(host="127.0.0.1", port=_free_port())
        state = {"active": True}

        def set_active(value: bool) -> bool:
            state["active"] = value
            return state["active"]

        server = DashboardServer(
            store,
            cfg,
            str(tmp_path),
            get_operation_active=lambda: state["active"],
            set_operation_active=set_active,
        )
        server.start()
        try:
            with _get(cfg, "/api/summary") as resp:
                summary = json.load(resp)
            assert summary["operation_active"] is True
            assert summary["operation_toggleable"] is True

            valid_headers = {
                "Origin": f"http://127.0.0.1:{cfg.port}",
                "Sec-Fetch-Site": "same-origin",
                "X-Dashboard-Token": server._control_token,
            }
            status, body = _post_operation(
                cfg,
                json.dumps({"active": False}).encode(),
                headers=valid_headers,
            )
            assert status == 200
            assert json.loads(body) == {"operation_active": False}
            assert state["active"] is False

            status, body = _post_operation(
                cfg, json.dumps({"active": True}).encode(), headers=valid_headers
            )
            assert status == 200
            assert json.loads(body) == {"operation_active": True}
            assert state["active"] is True
        finally:
            server.stop()

    @pytest.mark.parametrize(
        "payload",
        [
            b"{}",
            b'{"active": 1}',
            b'{"active": "false"}',
            b"not-json",
            b'{"a":"' + b"x" * 300 + b'"}',
        ],
    )
    def test_rejects_invalid_payloads(self, tmp_path, payload):
        store = EventStore(str(tmp_path / "events.db"), retention_days=7)
        cfg = DashboardConfig(host="127.0.0.1", port=_free_port())
        server = DashboardServer(
            store,
            cfg,
            str(tmp_path),
            get_operation_active=lambda: False,
            set_operation_active=lambda v: v,
        )
        server.start()
        try:
            headers = {
                "Origin": f"http://127.0.0.1:{cfg.port}",
                "Sec-Fetch-Site": "same-origin",
                "X-Dashboard-Token": server._control_token,
            }
            status, _ = _post_operation(cfg, payload, headers=headers)
            assert status == 400
        finally:
            server.stop()

    def test_rejects_cross_origin_and_non_json_csrf(self, tmp_path):
        store = EventStore(str(tmp_path / "events.db"), retention_days=7)
        cfg = DashboardConfig(host="127.0.0.1", port=_free_port())
        toggled = []
        server = DashboardServer(
            store,
            cfg,
            str(tmp_path),
            get_operation_active=lambda: True,
            set_operation_active=lambda v: (toggled.append(v), v)[1],
        )
        server.start()
        try:
            base = {
                "Origin": f"http://127.0.0.1:{cfg.port}",
                "Sec-Fetch-Site": "same-origin",
                "X-Dashboard-Token": server._control_token,
            }
            for extra_headers in [
                {"X-Dashboard-Token": server._control_token},  # sem Origin
                {
                    "Origin": f"http://127.0.0.1:{cfg.port}",
                    "X-Dashboard-Token": server._control_token,
                },  # sem Sec-Fetch-Site
                {**base, "Origin": f"http://localhost:{cfg.port}"},  # Origin != Host
                {**base, "Origin": "https://evil.example"},
                {**base, "Origin": f"http://127.0.0.1:{cfg.port + 1}"},
                {**base, "Origin": "null"},
                {**base, "Sec-Fetch-Site": "cross-site"},
                {**base, "Sec-Fetch-Site": "none"},
                {**base, "Content-Type": "text/plain"},
                {**base, "Host": "evil.example"},
                {"Origin": f"http://127.0.0.1:{cfg.port}", "Sec-Fetch-Site": "same-origin"},
                {**base, "X-Dashboard-Token": "wrong-token"},
            ]:
                status, _ = _post_operation(
                    cfg, b'{"active": false}', headers=extra_headers
                )
                assert status == 403, extra_headers
            assert toggled == []
        finally:
            server.stop()

    def test_returns_503_after_begin_shutdown(self, tmp_path):
        store = EventStore(str(tmp_path / "events.db"), retention_days=7)
        cfg = DashboardConfig(host="127.0.0.1", port=_free_port())
        toggled = []
        server = DashboardServer(
            store,
            cfg,
            str(tmp_path),
            get_operation_active=lambda: True,
            set_operation_active=lambda v: (toggled.append(v), v)[1],
        )
        server.start()
        try:
            server.begin_shutdown()
            headers = {
                "Origin": f"http://127.0.0.1:{cfg.port}",
                "Sec-Fetch-Site": "same-origin",
                "X-Dashboard-Token": server._control_token,
            }
            status, _ = _post_operation(cfg, b'{"active": false}', headers=headers)
            assert status == 503
            assert toggled == []
        finally:
            server.stop()

    def test_returns_409_when_unwired(self, running_server):
        server, cfg, _ = running_server
        headers = {
            "Origin": f"http://127.0.0.1:{cfg.port}",
            "Sec-Fetch-Site": "same-origin",
            "X-Dashboard-Token": server._control_token,
        }
        status, _ = _post_operation(cfg, b'{"active": false}', headers=headers)
        assert status == 409


_DASHBOARD_STATE_HARNESS = r"""
const { JSDOM } = require('jsdom');
const html = require('fs').readFileSync(0, 'utf8');
let esInstance = null;
const dom = new JSDOM(html, {
  runScripts: 'dangerously',
  beforeParse(w) {
    w.EventSource = class {
      constructor() {
        this.listeners = {};
        esInstance = this;
      }
      addEventListener(name, cb) { this.listeners[name] = cb; }
      close() { this.closed = true; }
    };
    w.fetch = () => new Promise(() => {});
    w.setInterval = () => 0;
  },
});
const w = dom.window, d = w.document;

function snapshot() {
  const banner = d.getElementById('alarm-banner');
  const card = d.getElementById('cam-cam_0');
  const sse = d.getElementById('sse-banner');
  return {
    connText: d.getElementById('conn-status').textContent,
    sseShow: sse.classList.contains('show'),
    bannerClass: banner.className,
    bannerMsg: d.getElementById('alarm-msg').textContent,
    intrusions: d.getElementById('s-intrusions').textContent,
    opShow: d.getElementById('op-controls').classList.contains('show'),
    opBadge: d.getElementById('op-badge').textContent,
    cardClass: card ? card.className : null,
    cardPill: card ? card.querySelector('.cam-pill').textContent : null,
    cardStatus: card ? card.querySelector('.cam-status').textContent : null,
    cardOverlayShow: card ? card.querySelector('.cam-overlay').classList.contains('show') : null,
    cardOverlayText: card ? card.querySelector('.cam-overlay').textContent : null,
    cardImgSrc: (
      card && card.querySelector('img')
        ? card.querySelector('img').getAttribute('src')
        : null
    ),
    modelBannerShow: d.getElementById('model-banner').classList.contains('show'),
    opBadgeClass: d.getElementById('op-badge').className,
  };
}

const results = {};

esInstance.onopen();
w.handleEvent({kind: 'OPERATION_START', message: 'Operacao iniciada.'});
w.updateCamera('cam_0', {online: true, has_frame: true});
results.healthy = snapshot();

w.handleEvent({
  kind: 'ATTENTION_START', camera_id: 'cam_0', zone_id: 'zona_atencao',
  track_id: 1, message: 'Atencao: pessoa #1',
});
results.n1 = snapshot();

w.handleEvent({
  kind: 'INTRUSION_START', camera_id: 'cam_0', zone_id: 'zona_perigo',
  track_id: 1, message: 'PERIGO IMINENTE: pessoa #1',
});
results.n2 = snapshot();

w.handleEvent({
  kind: 'INTRUSION_END', camera_id: 'cam_0', zone_id: 'zona_perigo',
  track_id: 1, message: 'Perigo encerrado: pessoa #1',
});
results.afterN2Exit = snapshot();

w.handleEvent({
  kind: 'ATTENTION_END', camera_id: 'cam_0', zone_id: 'zona_atencao',
  track_id: 1, message: 'Atencao encerrada: pessoa #1',
});
results.afterN1Exit = snapshot();

w.handleEvent({
  kind: 'INTRUSION_START', camera_id: 'cam_0', zone_id: 'zona_perigo',
  track_id: 2, message: 'PERIGO IMINENTE: pessoa #2',
});
w.handleEvent({kind: 'OPERATION_END', message: 'Operacao encerrada.'});
results.afterOpEnd = snapshot();

w.updateCamera('cam_0', {online: false, has_frame: true});
results.camOfflineWithFrame = snapshot();

w.updateCamera('cam_1', {online: false, has_frame: false});
const c1 = d.getElementById('cam-cam_1');
results.camOfflineNoFrame = {
  cardClass: c1.className,
  cardPill: c1.querySelector('.cam-pill').textContent,
  cardStatus: c1.querySelector('.cam-status').textContent,
  cardOverlayShow: c1.querySelector('.cam-overlay').classList.contains('show'),
};

esInstance.onerror();
results.sseDisconnected = snapshot();

// Replay historico nao deve alterar banner, badge ou contador; estado atual vem do servidor
const logsBeforeReplay = d.getElementById('log-list').children.length;
esInstance.onopen();
w.handleEvent({
  id: 901, is_replay: true, kind: 'INTRUSION_START',
  camera_id: 'cam_0', zone_id: 'zona_perigo', track_id: 9,
  message: 'PERIGO IMINENTE: pessoa #9',
});
w.handleEvent({
  id: 903, is_replay: true, kind: 'OPERATION_START',
  message: 'Operacao iniciada.',
});
results.replayIgnoredForLiveState = snapshot();
results.replayLogAdded = d.getElementById('log-list').children.length - logsBeforeReplay;

// Sincronizacao do servidor via /api/summary reconstroi alertas ativos
w.updateCamera('cam_0', {online: true, has_frame: true});
w.syncActiveAlerts([
  {kind: 'INTRUSION_START', camera_id: 'cam_0', zone_id: 'zona_perigo', track_id: 9},
]);
results.syncedActive = snapshot();
w.syncActiveAlerts([]);
results.syncedCleared = snapshot();

// Reconhecer intrusao nao deve ocultar novo alerta de atencao
w.handleEvent({
  id: 910, kind: 'INTRUSION_START', camera_id: 'cam_0',
  zone_id: 'zona_perigo', track_id: 5, message: 'PERIGO IMINENTE: pessoa #5',
});
w.acknowledgeAlerts();
w.handleEvent({
  id: 911, kind: 'ATTENTION_START', camera_id: 'cam_0',
  zone_id: 'zona_atencao', track_id: 6, message: 'Atencao: pessoa #6',
});
results.newAttentionAfterAckedIntrusion = snapshot();
w.handleEvent({
  id: 912, kind: 'INTRUSION_END', camera_id: 'cam_0',
  zone_id: 'zona_perigo', track_id: 5, message: 'Perigo encerrado: pessoa #5',
});
results.attentionAfterAckedIntrusionEnds = snapshot();

w.updateCamera('cam_0', {online: true, has_frame: true});
w.handleEvent({
  id: 920, kind: 'STREAM_LOST', camera_id: 'cam_0',
  message: 'Stream da camera cam_0 perdido.',
});
results.afterStreamLostEvent = snapshot();

// Blocker 3: EOF with active intrusion must NOT show live red banner or red camera border
w.updateCamera('cam_0', {online: true, has_frame: true});
w.handleEvent({kind: 'OPERATION_START', id: 925, message: 'Operacao iniciada.'});
w.handleEvent({
  id: 926, kind: 'INTRUSION_START', camera_id: 'cam_0', zone_id: 'zona_perigo',
  track_id: 7, message: 'PERIGO IMINENTE: pessoa #7',
});
w.handleEvent({
  id: 927, kind: 'STREAM_LOST', camera_id: 'cam_0',
  message: 'Stream da camera cam_0 perdido.',
});
results.intrusionAfterEofOffline = snapshot();

// Regression: acknowledging a live attention must NOT silently ack a hidden stale intrusion
w.updateCamera('cam_1', {online: true, has_frame: true});
w.handleEvent({
  id: 928, kind: 'ATTENTION_START', camera_id: 'cam_1', zone_id: 'zona_atencao',
  track_id: 8, message: 'Atencao: pessoa #8',
});
w.acknowledgeAlerts();
results.afterAckLiveAttentionWithStaleIntrusion = snapshot();

// Blocker 2: SSE reconnect after restart refreshes MJPEG img.src even without .offline
w.updateCamera('cam_0', {online: true, has_frame: true});
const imgBeforeRestart = d.getElementById('cam-cam_0').querySelector('img').getAttribute('src');
esInstance.onerror();
w.connectSSE();
esInstance.onopen();
w.updateCamera('cam_0', {online: true, has_frame: true});
results.imgBeforeRestart = imgBeforeRestart;
results.imgAfterSseReconnect = snapshot().cardImgSrc;

// Blocker 4: MODEL_UNAVAILABLE -> persistent banner + non-green degraded operation badge
w.handleEvent({
  id: 930, kind: 'MODEL_UNAVAILABLE',
  message: 'Modelo de deteccao indisponivel.',
});
results.modelUnavailable = snapshot();

console.log(JSON.stringify(results));
"""


def test_dashboard_dom_state_transitions():
    node = shutil.which("node")
    if node is None or subprocess.run(
        [node, "-e", "require('jsdom')"], capture_output=True, check=False
    ).returncode:
        pytest.skip("node + jsdom indisponíveis (NODE_PATH)")

    out = subprocess.run(
        [node, "-e", _DASHBOARD_STATE_HARNESS],
        input=dashboard_server._HTML,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout
    r = json.loads(out)

    assert "SSE conectado" in r["healthy"]["connText"]
    assert r["healthy"]["sseShow"] is False
    assert "healthy" in r["healthy"]["cardClass"]
    assert r["healthy"]["cardPill"] == "Saudável"
    assert "Vídeo saudável" in r["healthy"]["cardStatus"]
    assert r["healthy"]["cardOverlayShow"] is False
    assert "Operação ativa" in r["healthy"]["opBadge"]

    assert "show" in r["n1"]["bannerClass"] and "attention" in r["n1"]["bannerClass"]
    assert "ATENÇÃO" in r["n1"]["bannerMsg"]
    assert "attention" in r["n1"]["cardClass"] and "alarm" not in r["n1"]["cardClass"]
    assert r["n1"]["intrusions"] == "0"

    assert "show" in r["n2"]["bannerClass"] and "critical" in r["n2"]["bannerClass"]
    assert "INTRUSÃO" in r["n2"]["bannerMsg"]
    assert "alarm" in r["n2"]["cardClass"]
    assert r["n2"]["intrusions"] == "1"

    assert "show" in r["afterN2Exit"]["bannerClass"]
    assert "attention" in r["afterN2Exit"]["bannerClass"]
    assert "attention" in r["afterN2Exit"]["cardClass"]
    assert "alarm" not in r["afterN2Exit"]["cardClass"]

    assert "show" not in r["afterN1Exit"]["bannerClass"]
    assert "attention" not in r["afterN1Exit"]["cardClass"]
    assert "alarm" not in r["afterN1Exit"]["cardClass"]

    assert "show" not in r["afterOpEnd"]["bannerClass"]
    assert "Operação inativa" in r["afterOpEnd"]["opBadge"]

    assert "offline" in r["camOfflineWithFrame"]["cardClass"]
    assert r["camOfflineWithFrame"]["cardPill"] == "Indisponível"
    assert "Câmera indisponível" in r["camOfflineWithFrame"]["cardStatus"]
    assert r["camOfflineWithFrame"]["cardOverlayShow"] is True

    assert "offline" in r["camOfflineNoFrame"]["cardClass"]
    assert r["camOfflineNoFrame"]["cardPill"] == "Indisponível"
    assert "Câmera indisponível" in r["camOfflineNoFrame"]["cardStatus"]
    assert r["camOfflineNoFrame"]["cardOverlayShow"] is True

    assert "SSE desconectado" in r["sseDisconnected"]["connText"]
    assert r["sseDisconnected"]["sseShow"] is True
    assert "offline" in r["sseDisconnected"]["cardClass"]
    assert "healthy" not in r["sseDisconnected"]["cardClass"]
    assert r["sseDisconnected"]["cardPill"] == "Sem conexão"
    assert "ao vivo" not in r["sseDisconnected"]["cardStatus"]
    assert r["sseDisconnected"]["cardOverlayShow"] is True

    assert "show" not in r["replayIgnoredForLiveState"]["bannerClass"]
    assert "Operação inativa" in r["replayIgnoredForLiveState"]["opBadge"]
    assert r["replayIgnoredForLiveState"]["intrusions"] == "2"
    assert r["replayLogAdded"] == 2

    assert "show" in r["syncedActive"]["bannerClass"]
    assert "critical" in r["syncedActive"]["bannerClass"]
    assert "Pessoa #9" in r["syncedActive"]["bannerMsg"]

    assert "show" not in r["syncedCleared"]["bannerClass"]

    assert "show" in r["newAttentionAfterAckedIntrusion"]["bannerClass"]
    assert "attention" in r["newAttentionAfterAckedIntrusion"]["bannerClass"]
    assert "Pessoa #6" in r["newAttentionAfterAckedIntrusion"]["bannerMsg"]

    assert "show" in r["attentionAfterAckedIntrusionEnds"]["bannerClass"]
    assert "attention" in r["attentionAfterAckedIntrusionEnds"]["bannerClass"]
    assert "Pessoa #6" in r["attentionAfterAckedIntrusionEnds"]["bannerMsg"]

    assert "offline" in r["afterStreamLostEvent"]["cardClass"]
    assert "healthy" not in r["afterStreamLostEvent"]["cardClass"]
    assert r["afterStreamLostEvent"]["cardPill"] == "Indisponível"
    assert r["afterStreamLostEvent"]["cardOverlayShow"] is True

    # Blocker 3: stale alert banner on offline camera, no live red alarm class
    assert "stale" in r["intrusionAfterEofOffline"]["bannerClass"]
    assert "critical" not in r["intrusionAfterEofOffline"]["bannerClass"]
    assert "Último estado conhecido" in r["intrusionAfterEofOffline"]["bannerMsg"]
    assert "alarm" not in r["intrusionAfterEofOffline"]["cardClass"]
    assert "offline" in r["intrusionAfterEofOffline"]["cardClass"]

    # Acking live attention reveals the still-unacked stale intrusion instead of hiding both
    assert "stale" in r["afterAckLiveAttentionWithStaleIntrusion"]["bannerClass"]
    assert "INTRUSÃO" in r["afterAckLiveAttentionWithStaleIntrusion"]["bannerMsg"]

    # Blocker 2: MJPEG img.src reloaded on SSE reconnect after disconnect
    assert r["imgAfterSseReconnect"] != r["imgBeforeRestart"]
    assert "?r=" in r["imgAfterSseReconnect"]

    # Blocker 4: persistent model banner + red degraded operation badge
    assert r["modelUnavailable"]["modelBannerShow"] is True
    assert "err" in r["modelUnavailable"]["opBadgeClass"]
    assert "ok" not in r["modelUnavailable"]["opBadgeClass"]
    assert "modelo indisponível" in r["modelUnavailable"]["opBadge"]


def test_missing_snapshot_returns_portuguese_html_404_for_browser(running_server):
    _, cfg, _ = running_server
    req = urllib.request.Request(
        f"http://{cfg.host}:{cfg.port}/snapshots/snapshot_inexistente.jpg",
        headers={"Accept": "text/html,application/xhtml+xml"},
    )
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req, timeout=5)
    err = exc_info.value
    assert err.code == 404
    assert "text/html" in err.headers["Content-Type"]
    body = err.read().decode("utf-8")
    assert "Evidência indisponível" in body
    assert 'href="/"' in body


def test_summary_exposes_model_available_and_uptime(tmp_path):
    store = EventStore(str(tmp_path / "events.db"), retention_days=7)
    cfg = DashboardConfig(host="127.0.0.1", port=_free_port())
    server = DashboardServer(
        store, cfg, str(tmp_path),
        get_model_available=lambda: False,
    )
    server.start()
    try:
        with _get(cfg, "/api/summary") as resp:
            data = json.loads(resp.read())
        assert data["model_available"] is False
        assert isinstance(data["uptime_s"], (int, float))
        assert data["uptime_s"] >= 0.0
    finally:
        server.stop()


def test_log_timestamp_contrast_and_portuguese_uptime_label():
    assert ".log-item .time{color:#cbd5e1;" in dashboard_server._HTML
    assert "<h3>Tempo ativo</h3>" in dashboard_server._HTML


def test_camera_status_marks_stale_published_frame_offline_even_when_capture_is_fresh(tmp_path):
    store = EventStore(str(tmp_path / "events.db"), retention_days=7)
    cfg = DashboardConfig(host="127.0.0.1", port=_free_port())
    health = CameraHealth(camera_id="cam_stalled", online=True, last_frame_ts=time.monotonic())
    server = DashboardServer(
        store,
        cfg,
        str(tmp_path),
        camera_healths={"cam_stalled": health},
        health_cfg=HealthConfig(camera_timeout_s=5.0),
    )
    server.push_frame("cam_stalled", b"\xff\xd8\xff\xe0" + b"\x00" * 32)
    # Simulate stalled inference: capture health looks fresh, but last published JPEG is 6s old.
    server._frames._published_at["cam_stalled"] = time.monotonic() - 6.0
    server.start()
    try:
        with _get(cfg, "/api/summary") as resp:
            data = json.loads(resp.read())
        assert data["cameras_online"] == 0
        assert data["camera_status"]["cam_stalled"] == {"online": False, "has_frame": True}

        # Publishing a new JPEG immediately restores online=True.
        server.push_frame("cam_stalled", b"\xff\xd8\xff\xe0" + b"\x01" * 32)
        health.last_frame_ts = time.monotonic()
        with _get(cfg, "/api/summary") as resp:
            data = json.loads(resp.read())
        assert data["cameras_online"] == 1
        assert data["camera_status"]["cam_stalled"] == {"online": True, "has_frame": True}
    finally:
        server.stop()


def test_camera_status_avoids_startup_offline_blip_before_first_published_frame(tmp_path):
    store = EventStore(str(tmp_path / "events.db"), retention_days=7)
    cfg = DashboardConfig(host="127.0.0.1", port=_free_port())
    now = time.monotonic()
    health = CameraHealth(
        camera_id="cam_warmup",
        online=True,
        last_frame_ts=now - 8.0,
        online_since=now - 8.0,
    )
    server = DashboardServer(
        store,
        cfg,
        str(tmp_path),
        camera_healths={"cam_warmup": health},
        health_cfg=HealthConfig(camera_timeout_s=5.0),
    )
    server.start()
    try:
        with _get(cfg, "/api/summary") as resp:
            data = json.loads(resp.read())
        assert data["cameras_online"] == 1
        assert data["camera_status"]["cam_warmup"] == {"online": True, "has_frame": False}
    finally:
        server.stop()


def test_dashboard_http_server_has_enlarged_request_queue():
    assert dashboard_server._DashboardHTTPServer.request_queue_size >= 64
