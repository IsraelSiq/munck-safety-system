"""Critérios de aceite da revisão de segurança do dashboard: S1, S2, S3, S4 e S6."""
from __future__ import annotations

import http.client
import json
import os
import shutil
import socket
import stat
import subprocess
import time
from contextlib import closing, contextmanager
from pathlib import Path, PurePosixPath, PureWindowsPath
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from pydantic import ValidationError
from structlog.testing import capture_logs

from munck_safety.alarm import AlarmManager
from munck_safety.camera.capture import CameraCapture
from munck_safety.config import (
    AlarmConfig,
    CameraConfig,
    Config,
    DashboardConfig,
)
from munck_safety.dashboard import DashboardServer, EventStore
from munck_safety.dashboard.server import _HTML
from munck_safety.dashboard.store import _open_fd_identities, _sqlite_uri
from munck_safety.models import EventKind, SafetyEvent, Severity

REPO = Path(__file__).resolve().parent.parent


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _event(camera_id: str = "cam_a", **kw) -> SafetyEvent:
    return SafetyEvent(
        kind=EventKind.INTRUSION_START, severity=Severity.CRITICAL,
        camera_id=camera_id, track_id=1, zone_id="z1",
        frame=np.zeros((4, 4, 3), dtype=np.uint8), **{"message": "Intrusão", **kw},
    )


@pytest.fixture
def quiet_alarm(monkeypatch):
    monkeypatch.setattr(AlarmManager, "_init_sound", lambda self: "beep")
    monkeypatch.setattr(AlarmManager, "_play_alarm", lambda self: None)


@pytest.fixture
def dashboard(tmp_path, quiet_alarm):
    artifacts = tmp_path / "artifacts"
    store = EventStore(str(artifacts / "events.db"), retention_days=7)
    alarm = AlarmManager(AlarmConfig(artifacts_dir=str(artifacts)), store)
    cfg = DashboardConfig(port=_free_port())
    server = DashboardServer(store, cfg, str(artifacts))
    server.start()
    try:
        yield server, cfg, store, alarm, artifacts
    finally:
        server.stop()


def _request(cfg: DashboardConfig, path: str, host: str | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", cfg.port, timeout=5)
    headers = {"Host": host} if host is not None else {}
    conn.request("GET", path, headers=headers)
    resp = conn.getresponse()
    body = resp.read() if path not in ("/events/stream",) else b""
    conn.close()
    return resp, body


# --- S1: dashboard só em loopback --------------------------------------------

def test_s1_default_e_configs_versionadas_sao_loopback():
    assert DashboardConfig().host == "127.0.0.1"
    for path in sorted((REPO / "config").glob("*.json")):
        assert Config.from_file(path).dashboard.host == "127.0.0.1", path.name


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.0.10", "::", "example.com", ""])
def test_s1_bind_fora_de_loopback_e_rejeitado(host):
    with pytest.raises(ValidationError, match="não é loopback"):
        DashboardConfig(host=host)


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
def test_s1_bind_loopback_aceito(host):
    assert DashboardConfig(host=host).host == host


def test_s1_listener_so_em_loopback_e_rotas_locais_funcionam(dashboard):
    server, cfg, store, alarm, _ = dashboard
    assert server._server.server_address[0] == "127.0.0.1"
    alarm.handle(_event())
    server.push_frame("cam_a", b"\xff\xd8\xff-frame")

    for path, ctype in [
        ("/", "text/html"),
        ("/api/summary", "application/json"),
        ("/api/events", "application/json"),
        ("/api/export.csv", "text/csv"),
    ]:
        resp, _ = _request(cfg, path)
        assert resp.status == 200, path
        assert resp.headers.get_content_type() == ctype, path

    for path, ctype in [
        ("/events/stream", "text/event-stream"),
        ("/camera/cam_a/stream", "multipart/x-mixed-replace"),
    ]:
        conn = http.client.HTTPConnection("127.0.0.1", cfg.port, timeout=5)
        conn.request("GET", path)
        resp = conn.getresponse()
        assert resp.status == 200, path
        assert resp.headers.get_content_type() == ctype, path
        assert resp.fp.readline(), path
        conn.close()


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8080", "10.0.0.5", "[::1"])
def test_s1_host_header_externo_e_bloqueado(dashboard, host):
    _, cfg, *_ = dashboard
    resp, _ = _request(cfg, "/api/summary", host=host)
    assert resp.status == 403
    assert resp.getheader("Access-Control-Allow-Origin") is None


@pytest.mark.parametrize(("path", "status"), [("/", 200), ("/snapshots/missing.jpg", 404)])
def test_dashboard_html_bloqueia_enquadramento(dashboard, path, status):
    _, cfg, *_ = dashboard
    conn = http.client.HTTPConnection("127.0.0.1", cfg.port, timeout=5)
    try:
        conn.request("GET", path, headers={"Accept": "text/html"})
        resp = conn.getresponse()
        assert resp.status == status
        assert resp.headers.get_content_type() == "text/html"
        assert resp.getheader("X-Frame-Options") == "DENY"
        assert resp.getheader("Content-Security-Policy") == "frame-ancestors 'none'"
    finally:
        conn.close()


def test_s1_host_header_local_aceito(dashboard):
    _, cfg, *_ = dashboard
    for host in (f"127.0.0.1:{cfg.port}", f"localhost:{cfg.port}", "localhost"):
        resp, _ = _request(cfg, "/api/summary", host=host)
        assert resp.status == 200, host
        assert resp.getheader("Access-Control-Allow-Origin") is None


# --- S2: /snapshots/ só serve JPG registrado em evento ------------------------

def test_s2_snapshot_registrado_e_servido_como_jpeg(dashboard):
    _, cfg, store, alarm, artifacts = dashboard
    alarm.handle(_event())
    name = store.query()["items"][0]["snapshot"]

    resp, body = _request(cfg, f"/snapshots/{name}")
    assert resp.status == 200
    assert resp.headers.get_content_type() == "image/jpeg"
    assert resp.getheader("X-Content-Type-Options") == "nosniff"
    assert body == (artifacts / "snapshots" / name).read_bytes()


def test_s2_internos_e_entradas_invalidas_dao_404(dashboard):
    _, cfg, store, alarm, artifacts = dashboard
    alarm.handle(_event())
    snaps = artifacts / "snapshots"
    real = store.query()["items"][0]["snapshot"]
    jpeg = (snaps / real).read_bytes()

    shutil.copy(artifacts / "events.db", snaps / "events.db")
    shutil.copy(artifacts / "events.jsonl", snaps / "events.jsonl")
    (snaps / "clip.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42")
    (snaps / "page.html").write_text("<script>alert(1)</script>")
    (snaps / "snapshot_orfao.jpg").write_bytes(jpeg)              # sem evento
    (snaps / "snapshot_link.jpg").symlink_to(artifacts / "events.db")
    (snaps / "snapshot_falso.jpg").write_bytes(b"SQLite format 3\x00")
    for name in ("snapshot_link.jpg", "snapshot_falso.jpg", "events.db"):
        store.save(_event(), snapshot_path=name)

    for path in [
        "/snapshots/events.db", "/snapshots/events.db-wal", "/snapshots/events.jsonl",
        "/snapshots/clip.mp4", "/snapshots/page.html", "/snapshots/snapshot_orfao.jpg",
        "/snapshots/snapshot_link.jpg", "/snapshots/snapshot_falso.jpg",
        "/snapshots/..%2Fevents.db", "/snapshots/%2e%2e/events.jsonl",
        "/snapshots/../events.db", "/snapshots/..%2F..%2F..%2Fetc%2Fpasswd",
        f"/snapshots/%2F{artifacts}%2Fevents.db", "/snapshots/", "/events.db",
        "/events.jsonl", "/artifacts/events.db",
    ]:
        resp, body = _request(cfg, path)
        assert resp.status == 404, path
        assert b"SQLite" not in body and b"INTRUSION" not in body, path

    resp, _ = _request(cfg, f"/snapshots/{real}")
    assert resp.status == 200


# --- S3: DOM do dashboard sem interpretação de HTML ---------------------------

def test_s3_script_nao_usa_innerhtml_nem_handlers_inline():
    assert "innerHTML" not in _HTML
    assert "insertAdjacentHTML" not in _HTML
    assert " onclick=" not in _HTML and " onerror=" not in _HTML


_DOM_HARNESS = r"""
const { JSDOM } = require('jsdom');
const html = require('fs').readFileSync(0, 'utf8');
const dom = new JSDOM(html, {
  runScripts: 'dangerously',
  beforeParse(w) {
    w.EventSource = class { addEventListener() {} close() {} };
    w.fetch = () => new Promise(() => {});
    w.setInterval = () => 0;
  },
});
const w = dom.window, d = w.document;
const P = '<img src=x onerror="window.__pwned=1">';
const CAM = 'x" onmouseover="window.__pwned=2"><svg onload=window.__pwned=3>';
w.handleEvent({kind: 'INTRUSION_START', camera_id: CAM, track_id: P, zone_id: P,
               message: P, ts: P, is_replay: true});
w.handleEvent({kind: P, camera_id: CAM, message: 'm'});
w.updateCamera(CAM, {online: true, has_frame: true});
w.handleEvent({kind: 'CAMERA_ONLINE', camera_id: 'cam_ok', message: 'normal'});
const log = d.getElementById('log-list');
const card = d.getElementById('cam-' + CAM);
console.log(JSON.stringify({
  pwned: w.__pwned === undefined ? null : w.__pwned,
  injected: d.querySelectorAll(
    '#log-list img, #log-list svg, #cameras svg, [onerror], [onmouseover], [onload]').length,
  logItems: log.children.length,
  firstMsg: log.firstElementChild.querySelector('.msg').textContent,
  intrusionMsg: log.children[2].querySelector('.msg').textContent,
  badge: log.children[1].querySelector('.badge').textContent,
  badgeClasses: log.children[1].className,
  cardTitle: card && card.querySelector('h3').textContent,
  imgSrc: card && card.querySelector('img').getAttribute('src'),
  imgAlt: card && card.querySelector('img').getAttribute('alt'),
}));
"""


def test_s3_payloads_ficam_literais_no_dom():
    node = shutil.which("node")
    if node is None or subprocess.run(
        [node, "-e", "require('jsdom')"], capture_output=True, check=False
    ).returncode:
        pytest.skip("node + jsdom indisponíveis (NODE_PATH)")
    out = subprocess.run(
        [node, "-e", _DOM_HARNESS], input=_HTML, capture_output=True,
        text=True, check=True, timeout=30,
    ).stdout
    r = json.loads(out)
    payload = '<img src=x onerror="window.__pwned=1">'
    cam = 'x" onmouseover="window.__pwned=2"><svg onload=window.__pwned=3>'
    assert r["pwned"] is None
    assert r["injected"] == 0
    assert r["logItems"] == 3
    assert r["firstMsg"] == "[cam_ok] normal"
    assert r["intrusionMsg"] == f"[{cam}] #{payload} {payload}"
    assert r["badge"] == payload
    assert r["badgeClasses"] == "log-item"
    assert r["cardTitle"] == cam and r["imgAlt"] == cam
    assert r["imgSrc"] == f"/camera/{_encode_uri_component(cam)}/stream"


def _encode_uri_component(s: str) -> str:
    from urllib.parse import quote
    return quote(s, safe="-_.!~*'()")


# --- S4: URL RTSP nunca vai para o log ---------------------------------------

SECRETS = ("usr_SYNTH", "pw_SYNTH", "tok_SYNTH")


def _rtsp_url() -> str:
    return f"rtsp://usr_SYNTH:pw_SYNTH@127.0.0.1:{_free_port()}/live?token=tok_SYNTH"


def test_s4_falha_e_reconexao_nao_registram_credenciais(monkeypatch, capfd):
    cam = CameraCapture(CameraConfig(camera_id="cam_rtsp", source=_rtsp_url(),
                                     reconnect_delay_s=0.05))
    attempts = []
    real_open = cam._open

    def counting_open(source):
        attempts.append(source)
        if len(attempts) >= 3:
            cam._stop_event.set()
        return real_open(source)

    monkeypatch.setattr(cam, "_open", counting_open)
    with capture_logs() as logs:
        cam._run()
    err = capfd.readouterr()

    failures = [e for e in logs if e["event"] == "camera_open_failed"]
    assert len(failures) == 3
    assert all(e["source_kind"] == "url:rtsp" and e["camera_id"] == "cam_rtsp"
               for e in failures)
    dumped = json.dumps(logs, default=str) + err.out + err.err
    for secret in SECRETS:
        assert secret not in dumped


def test_s4_stream_perdido_nao_registra_credenciais(monkeypatch):
    cam = CameraCapture(CameraConfig(camera_id="cam_rtsp", source=_rtsp_url(),
                                     reconnect_delay_s=0.05))
    opened = []

    class FakeCap:
        def isOpened(self):
            return True

        def read(self):
            return False, None

        def get(self, _):
            return 0

        def release(self):
            pass

    def fake_open(source):
        opened.append(source)
        return FakeCap()

    def stop_on_reconnect():
        cam._stop_event.set()

    monkeypatch.setattr(cam, "_open", fake_open)
    monkeypatch.setattr(cam, "_wait_reconnect", stop_on_reconnect)
    with capture_logs() as logs:
        cam._run()
    assert opened
    assert any(e["event"] == "stream_lost" for e in logs)
    dumped = json.dumps(logs, default=str)
    for secret in SECRETS:
        assert secret not in dumped


@pytest.mark.parametrize("source,kind", [
    (0, "device"), ("rtsp://u:p@h/x", "url:rtsp"), ("http://h/x?token=t", "url:http"),
    ("clips/demo.mp4", "file"), (r"C:\clips\demo.mp4", "file"),
    ("http://[::1/x?token=tok_SYNTH", "unknown"),
])
def test_s4_classificacao_da_fonte(source, kind):
    from munck_safety.camera.capture import _source_kind
    assert _source_kind(source) == kind


# --- S6: retenção apaga SQLite, JPG e JSONL expirados --------------------------

def _backdate(path: Path, ts: float) -> None:
    os.utime(path, (ts, ts), follow_symlinks=False)


def test_s6_lote_expirado_removido_e_atual_preservado(tmp_path, quiet_alarm):
    artifacts = tmp_path / "artifacts"
    store = EventStore(str(artifacts / "events.db"), retention_days=7)
    alarm = AlarmManager(AlarmConfig(artifacts_dir=str(artifacts)), store)
    old_ts = time.time() - 10 * 86400
    snaps = artifacts / "snapshots"

    alarm.handle(_event(camera_id="cam_old"))
    old_snap, = snaps.iterdir()
    _backdate(old_snap, old_ts)
    with store._conn() as conn:
        conn.execute("UPDATE events SET ts = ?", (old_ts,))
    old_line = json.loads((artifacts / "events.jsonl").read_text())
    old_line["ts"] = "2000-01-01T00:00:00+00:00"
    (artifacts / "events.jsonl").write_text(json.dumps(old_line) + "\n")

    orphan = snaps / "snapshot_orfao_cam_old.jpg"
    orphan.write_bytes(b"\xff\xd8\xff")
    _backdate(orphan, old_ts)
    outside = tmp_path / "fora.jpg"
    outside.write_bytes(b"\xff\xd8\xff")
    _backdate(outside, old_ts)
    link = snaps / "snapshot_link.jpg"
    link.symlink_to(outside)
    _backdate(link, old_ts)
    unrelated = snaps / "leia-me.txt"
    unrelated.write_text("x")
    _backdate(unrelated, old_ts)

    alarm.handle(_event(camera_id="cam_new"))

    with capture_logs() as logs:
        from munck_safety.app import _purge_expired
        _purge_expired(store, alarm, retention_days=7)

    remaining = sorted(p.name for p in snaps.iterdir())
    assert not old_snap.exists() and not orphan.exists()
    assert any("cam_new" in n for n in remaining)
    assert link.is_symlink() and outside.exists()      # symlink não é seguido
    assert unrelated.exists()                           # fora da allowlist
    items = store.query()["items"]
    assert [i["camera_id"] for i in items] == ["cam_new"]
    lines = (artifacts / "events.jsonl").read_text().splitlines()
    assert [json.loads(line)["camera_id"] for line in lines] == ["cam_new"]
    wal = artifacts / "events.db-wal"
    assert not wal.exists() or b"cam_old" not in wal.read_bytes()
    assert b"cam_old" not in (artifacts / "events.db").read_bytes()
    purged = next(e for e in logs if e["event"] == "artifacts_purged")
    assert purged["snapshots"] == 2 and purged["jsonl_records"] == 1


def test_retention_uses_one_cutoff_and_keeps_the_boundary(tmp_path, quiet_alarm, monkeypatch):
    import munck_safety.app as app

    retention_days = 7
    now = 2_000_000_000.0
    cutoff = now - retention_days * 86400
    clock = Mock(side_effect=[now, now + 1])
    monkeypatch.setattr(app, "time", SimpleNamespace(time=clock))
    store = EventStore(str(tmp_path / "events.db"), retention_days=retention_days)
    monkeypatch.setattr(store, "_cutoff", lambda: cutoff + 1)
    alarm = AlarmManager(AlarmConfig(artifacts_dir=str(tmp_path)), store)
    snapshots = tmp_path / "snapshots"
    for camera_id, ts in [("old", cutoff - 0.5), ("boundary", cutoff), ("fresh", cutoff + 1)]:
        alarm.handle(_event(camera_id=camera_id, timestamp=ts))
        snap, = snapshots.glob(f"*_{camera_id}_INTRUSION_START.jpg")
        _backdate(snap, ts)

    checkpoint = store._checkpoint_wal

    def checkpoint_after_cutoff():
        clock.assert_called_once_with()
        checkpoint()

    monkeypatch.setattr(store, "_checkpoint_wal", checkpoint_after_cutoff)
    app._purge_expired(store, alarm, retention_days)

    clock.assert_called_once_with()
    with store._ro_conn() as conn:
        assert conn.execute("SELECT camera_id FROM events ORDER BY ts").fetchall() == [
            ("boundary",), ("fresh",),
        ]
    rows = (tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(row)["camera_id"] for row in rows] == ["boundary", "fresh"]
    assert not list(snapshots.glob("*_old_*.jpg"))
    assert list(snapshots.glob("*_boundary_*.jpg"))
    assert list(snapshots.glob("*_fresh_*.jpg"))


def test_runtime_jsonl_and_sqlite_use_the_same_event_timestamp(tmp_path, quiet_alarm):
    store = EventStore(str(tmp_path / "events.db"))
    alarm = AlarmManager(AlarmConfig(artifacts_dir=str(tmp_path)), store)
    ts = 1_700_000_000.125

    alarm.handle(_event(timestamp=ts))

    record = json.loads((tmp_path / "events.jsonl").read_text(encoding="utf-8"))
    with store._ro_conn() as conn:
        assert conn.execute("SELECT ts, ts_iso FROM events").fetchone() == (
            ts, record["ts"],
        )
    assert record["ts"] == "2023-11-14T22:13:20.125000+00:00"


@pytest.mark.parametrize("timestamp", [None, float("nan"), float("inf")])
def test_runtime_jsonl_falls_back_for_invalid_timestamp(tmp_path, quiet_alarm, timestamp):
    from datetime import datetime

    alarm = AlarmManager(AlarmConfig(artifacts_dir=str(tmp_path)))
    before = time.time()
    alarm.handle(_event(timestamp=timestamp))
    record = json.loads((tmp_path / "events.jsonl").read_text(encoding="utf-8"))
    assert before - 1e-6 <= datetime.fromisoformat(record["ts"]).timestamp() <= time.time()


def test_jsonl_purge_does_not_replace_when_nothing_expired(tmp_path, quiet_alarm, monkeypatch):
    alarm = AlarmManager(AlarmConfig(artifacts_dir=str(tmp_path)))
    alarm.handle(_event(timestamp=3600))
    path = tmp_path / "events.jsonl"
    original = path.read_bytes()
    replace = Mock()
    monkeypatch.setattr(os, "replace", replace)

    alarm.purge_older_than(3600)

    replace.assert_not_called()
    assert path.read_bytes() == original
    assert not list(tmp_path.glob(".events.jsonl.*"))


def test_jsonl_purge_streams_and_preserves_original_on_failure(tmp_path, quiet_alarm, monkeypatch):
    import munck_safety.alarm.manager as manager

    alarm = AlarmManager(AlarmConfig(artifacts_dir=str(tmp_path)))
    alarm.handle(_event(timestamp=3600, message="x" * 16384))
    alarm.handle(_event(timestamp=0))
    path = tmp_path / "events.jsonl"
    original = path.read_bytes()
    parse_ts = manager._record_ts

    def fail_on_second_line(line):
        ts = parse_ts(line)
        if ts == 0:
            temp, = tmp_path.glob(".events.jsonl.*")
            assert temp.stat().st_size > 0
            raise OSError("falha durante a limpeza")
        return ts

    monkeypatch.setattr(manager, "_record_ts", fail_on_second_line)
    with capture_logs() as logs:
        alarm.purge_older_than(3600)

    assert path.read_bytes() == original
    assert not list(tmp_path.glob(".events.jsonl.*"))
    assert any(e["event"] == "event_log_purge_failed" for e in logs)


@pytest.mark.parametrize("nofollow", [True, False])
def test_jsonl_append_rejects_replaced_symlink(tmp_path, quiet_alarm, monkeypatch, nofollow):
    import munck_safety.alarm.manager as manager

    flag = getattr(os, "O_NOFOLLOW", 0) if nofollow else 0
    if nofollow and not flag:
        pytest.skip("O_NOFOLLOW indisponível")
    monkeypatch.setattr(manager, "_LOG_NOFOLLOW", flag)
    artifacts = tmp_path / "artifacts"
    store = EventStore(str(artifacts / "events.db"))
    alarm = AlarmManager(AlarmConfig(artifacts_dir=str(artifacts)), store)
    alarm.handle(_event())
    path = artifacts / "events.jsonl"
    outside = tmp_path / "outside.jsonl"
    outside.write_bytes(b"unchanged\n")
    path.unlink()
    path.symlink_to(outside)

    with capture_logs() as logs:
        assert alarm.handle(_event()) is not None

    assert outside.read_bytes() == b"unchanged\n"
    assert any(e["event"] == "event_log_error" for e in logs)


@pytest.mark.parametrize("backend", ["sqlite", "jpg", "jsonl"])
def test_retention_isolates_backend_failures(tmp_path, quiet_alarm, monkeypatch, backend):
    import sqlite3

    from munck_safety.app import _purge_expired

    store = EventStore(str(tmp_path / "events.db"))
    alarm = AlarmManager(AlarmConfig(artifacts_dir=str(tmp_path)), store)
    alarm.handle(_event(camera_id="old", timestamp=0))
    old, = (tmp_path / "snapshots").iterdir()
    _backdate(old, 0)
    alarm.handle(_event(camera_id="fresh"))
    path = tmp_path / "events.jsonl"
    original = path.read_bytes()

    if backend == "sqlite":
        monkeypatch.setattr(store, "purge_old", Mock(side_effect=sqlite3.OperationalError))
        warning = "event_purge_failed"
    elif backend == "jpg":
        unlink = os.unlink

        def deny_snapshot(name, **kwargs):
            if Path(name).name == old.name:
                raise PermissionError("snapshot bloqueado")
            unlink(name, **kwargs)

        monkeypatch.setattr(os, "unlink", deny_snapshot)
        warning = "snapshot_purge_failed"
    else:
        def deny_replacement(source, destination, **_):
            assert (tmp_path / source).parent == tmp_path
            assert (tmp_path / source).read_bytes() == original.splitlines(keepends=True)[1]
            assert tmp_path / destination == path
            raise PermissionError("log bloqueado")

        monkeypatch.setattr(os, "replace", deny_replacement)
        warning = "event_log_purge_failed"

    with capture_logs() as logs:
        _purge_expired(store, alarm, retention_days=7)

    assert any(e["event"] == warning for e in logs)
    with store._ro_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM events WHERE ts = 0").fetchone() == (
            int(backend in ("sqlite", "jpg")),
        )
    assert old.exists() == (backend == "jpg")
    assert path.read_bytes() == (
        original if backend == "jsonl" else original.splitlines(keepends=True)[1]
    )
    assert not list(tmp_path.glob(".events.jsonl.*"))


def test_s6_falha_de_descarte_e_registrada_sem_dados(tmp_path, quiet_alarm, monkeypatch):
    artifacts = tmp_path / "artifacts"
    alarm = AlarmManager(AlarmConfig(artifacts_dir=str(artifacts)))
    snap = artifacts / "snapshots" / "snapshot_x_cam_a_INTRUSION_START.jpg"
    snap.write_bytes(b"\xff\xd8\xff")
    _backdate(snap, 0)

    def deny(path, **_):
        raise PermissionError(13, "denied", str(path))

    monkeypatch.setattr(os, "unlink", deny)
    with capture_logs() as logs:
        alarm.purge_older_than(time.time())
    assert snap.exists()
    failure, = [e for e in logs if e["event"] == "snapshot_purge_failed"]
    assert failure == {"event": "snapshot_purge_failed", "log_level": "warning",
                       "file": snap.name, "error": "PermissionError"}
    assert str(artifacts) not in json.dumps(logs)


def test_s1_dashboard_desativado_nao_valida_host():
    assert DashboardConfig(enabled=False, host="0.0.0.0").enabled is False


def test_s6_jsonl_truncado_no_meio_de_utf8_nao_quebra_o_purge(tmp_path, quiet_alarm):
    artifacts = tmp_path / "artifacts"
    alarm = AlarmManager(AlarmConfig(artifacts_dir=str(artifacts)))
    current = json.dumps({"ts": "2999-01-01T00:00:00+00:00", "message": "atual"}) + "\n"
    (artifacts / "events.jsonl").write_bytes(
        b'{"ts": "2000-01-01T00:00:00+00:00", "message": "Intrus\xc3\n'
        + current.encode()
    )
    alarm.purge_older_than(time.time())
    assert (artifacts / "events.jsonl").read_text(encoding="utf-8") == current


@pytest.mark.parametrize("days", [0, -1])
def test_s6_retencao_menor_que_um_dia_e_rejeitada(days):
    with pytest.raises(ValidationError, match="retention_days"):
        DashboardConfig(retention_days=days)


def test_s2_s6_snapshot_legado_na_raiz_e_migrado(dashboard, quiet_alarm):
    _, cfg, store, _, artifacts = dashboard
    name = "snapshot_20260101T000000000000_cam_a_INTRUSION_START.jpg"
    (artifacts / name).write_bytes(b"\xff\xd8\xfflegado")
    _backdate(artifacts / name, time.time() - 10 * 86400)
    (artifacts / "snapshot_link_legado.jpg").symlink_to(artifacts / "events.db")
    store.save(_event(), snapshot_path=name)

    alarm = AlarmManager(AlarmConfig(artifacts_dir=str(artifacts)), store)

    assert not (artifacts / name).exists()
    assert (artifacts / "snapshot_link_legado.jpg").is_symlink()
    resp, body = _request(cfg, f"/snapshots/{name}")
    assert resp.status == 200 and body == b"\xff\xd8\xfflegado"
    alarm.purge_older_than(time.time() - 7 * 86400)
    assert (artifacts / "snapshots" / name).exists()


def test_snapshot_retention_prefers_sqlite_and_preserves_shared_live_references(dashboard):
    from munck_safety.app import _purge_expired

    _, cfg, store, alarm, artifacts = dashboard
    now = time.time()
    old = now - 10 * 86400
    alive = "snapshot_linked_alive.jpg"
    expired = "snapshot_linked_expired.jpg"
    shared = "snapshot_linked_shared.jpg"
    orphan = "snapshot_old_orphan.jpg"
    new_orphan = "snapshot_new_orphan.jpg"
    snaps = artifacts / "snapshots"
    for name, mtime in [(alive, old), (expired, now), (shared, old),
                        (orphan, old), (new_orphan, now)]:
        (snaps / name).write_bytes(b"\xff\xd8\xff")
        _backdate(snaps / name, mtime)
    for name, ts in [(alive, now), (expired, old), (shared, now), (shared, old)]:
        store.save(_event(timestamp=ts), snapshot_path=name)

    _purge_expired(store, alarm, retention_days=7)

    assert {p.name for p in snaps.iterdir()} == {alive, shared, new_orphan}
    assert _request(cfg, f"/snapshots/{alive}")[0].status == 200
    assert _request(cfg, f"/snapshots/{shared}")[0].status == 200
    assert _request(cfg, f"/snapshots/{expired}")[0].status == 404


@pytest.mark.parametrize("dir_fd_ok", [True, False])
@pytest.mark.parametrize("redirect", ["artifacts", "snapshots"])
def test_evidence_operations_refuse_redirected_roots(
    tmp_path, quiet_alarm, monkeypatch, dir_fd_ok, redirect,
):
    import munck_safety.alarm.manager as manager
    from munck_safety.app import _purge_expired

    if dir_fd_ok and not manager._DIR_FD_OK:
        pytest.skip("dir_fd indisponível")
    monkeypatch.setattr(manager, "_DIR_FD_OK", dir_fd_ok)
    root = tmp_path / "artifacts"
    outside = tmp_path / "outside"
    moved = tmp_path / "original"
    root_store = EventStore(str(root / "events.db"))
    alarm = AlarmManager(AlarmConfig(artifacts_dir=str(root)), root_store)
    outside_store = EventStore(str(outside / "events.db"))
    other_alarm = AlarmManager(AlarmConfig(artifacts_dir=str(outside)), outside_store)
    other_alarm.handle(_event(timestamp=3600))
    outside_snap, = (outside / "snapshots").glob("*.jpg")
    _backdate(outside_snap, 3600)
    outside_legacy = outside / "snapshot_outside_legacy.jpg"
    outside_legacy.write_bytes(b"\xff\xd8\xfflegacy")
    root_legacy = root / outside_legacy.name
    root_legacy.write_bytes(b"\xff\xd8\xffroot")
    outside_log = (outside / "events.jsonl").read_bytes()
    outside_db_files = {
        outside / name: (outside / name).read_bytes()
        for name in ("events.db", "events.db-wal", "events.db-shm")
    }
    replaced = root if redirect == "artifacts" else root / "snapshots"
    destination = outside if redirect == "artifacts" else outside / "snapshots"
    replaced.rename(moved)
    replaced.symlink_to(destination, target_is_directory=True)

    _purge_expired(root_store, alarm, retention_days=7)
    alarm._adopt_legacy_snapshots()
    result = alarm.handle(_event())
    root_store.close()

    assert set((outside / "snapshots").iterdir()) == {outside_snap}
    assert outside_legacy.read_bytes() == b"\xff\xd8\xfflegacy"
    assert (outside / "events.jsonl").read_bytes() == outside_log
    for path, before in outside_db_files.items():
        assert path.read_bytes() == before
    with outside_store._ro_conn() as conn:
        assert conn.execute("SELECT ts FROM events").fetchall() == [(3600.0,)]
    if redirect == "artifacts":
        assert result is None
        assert (moved / root_legacy.name).read_bytes() == b"\xff\xd8\xffroot"
        assert not (moved / "events.jsonl").exists()
    else:
        assert result is not None
        assert root_legacy.read_bytes() == b"\xff\xd8\xffroot"
        assert (root / "events.jsonl").exists()


@pytest.mark.parametrize("dir_fd_ok", [True, False])
def test_snapshot_replaced_after_stat_is_not_deleted(tmp_path, quiet_alarm, monkeypatch, dir_fd_ok):
    import munck_safety.alarm.manager as manager

    if dir_fd_ok and not manager._DIR_FD_OK:
        pytest.skip("dir_fd indisponível")
    monkeypatch.setattr(manager, "_DIR_FD_OK", dir_fd_ok)
    alarm = AlarmManager(AlarmConfig(artifacts_dir=str(tmp_path)))
    snapshots = tmp_path / "snapshots"
    candidate = snapshots / "snapshot_candidate.jpg"
    candidate.write_bytes(b"\xff\xd8\xffold")
    _backdate(candidate, 3600)
    incoming = tmp_path / "incoming.jpg"
    incoming.write_bytes(b"\xff\xd8\xffreplacement")
    rename = os.rename

    def replace_after_stat(source, destination, **kwargs):
        if Path(source).name == candidate.name:
            rename(incoming, candidate)
        return rename(source, destination, **kwargs)

    monkeypatch.setattr(os, "rename", replace_after_stat)
    alarm.purge_older_than(7200)

    assert not incoming.exists()
    assert candidate.read_bytes() == b"\xff\xd8\xffreplacement"
    assert list(snapshots.iterdir()) == [candidate]


def test_sqlite_initial_open_rejects_transient_root_swap(tmp_path, monkeypatch):
    import sqlite3

    if _open_fd_identities() is None:
        pytest.skip("enumeração de descritores indisponível")
    evidence = tmp_path / "evidence"
    outside = tmp_path / "outside"
    parked = tmp_path / "parked"
    foreign_db = outside / "events.db"
    with closing(EventStore(str(foreign_db))) as foreign:
        foreign.save(_event(camera_id="foreign", timestamp=2))
    original = foreign_db.read_bytes()
    connect = sqlite3.connect

    def connect_during_swap(*args, **kwargs):
        evidence.rename(parked)
        try:
            outside.rename(evidence)
            try:
                return connect(*args, **kwargs)
            finally:
                evidence.rename(outside)
        finally:
            parked.rename(evidence)

    raced_connect = Mock(side_effect=connect_during_swap)
    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", raced_connect)
        with pytest.raises(sqlite3.OperationalError, match="redirecionado ou substituído"):
            EventStore(str(evidence / "events.db"))
    raced_connect.assert_called_once()

    assert set(outside.iterdir()) == {foreign_db}
    assert foreign_db.read_bytes() == original
    with closing(connect(f"{foreign_db.as_uri()}?immutable=1", uri=True)) as conn:
        assert conn.execute("SELECT camera_id FROM events").fetchall() == [("foreign",)]


def test_sqlite_purge_does_not_reopen_database_during_transient_root_swap(tmp_path, monkeypatch):
    import sqlite3

    evidence = tmp_path / "evidence"
    outside = tmp_path / "outside"
    parked = tmp_path / "parked"
    store = EventStore(str(evidence / "events.db"))
    foreign = EventStore(str(outside / "events.db"))
    store.save(_event(camera_id="original", timestamp=1))
    foreign.save(_event(camera_id="foreign", timestamp=2))
    foreign.close()
    connect = sqlite3.connect

    def connect_during_swap(*args, **kwargs):
        evidence.rename(parked)
        try:
            outside.rename(evidence)
            try:
                return connect(*args, **kwargs)
            finally:
                evidence.rename(outside)
        finally:
            parked.rename(evidence)

    raced_connect = Mock(side_effect=connect_during_swap)
    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", raced_connect)
        assert store.purge_old(10) == 1
        with store._ro_conn() as conn:
            assert conn.execute("SELECT camera_id FROM events").fetchall() == []
        store.close()
        raced_connect.assert_not_called()

    restored_foreign = EventStore(str(outside / "events.db"))
    try:
        with restored_foreign._ro_conn() as conn:
            assert conn.execute("SELECT camera_id FROM events").fetchall() == [("foreign",)]
    finally:
        restored_foreign.close()


def test_expired_linked_snapshot_with_failed_unlink_is_retried(dashboard, monkeypatch):
    from munck_safety.app import _purge_expired

    _, cfg, store, alarm, artifacts = dashboard
    now = time.time()
    old = now - 8 * 86400
    alarm.handle(_event(camera_id="expired_snapshot", timestamp=old))
    store.save(_event(camera_id="expired_no_snapshot", timestamp=old))
    candidate, = (artifacts / "snapshots").glob("*.jpg")
    _backdate(candidate, now + 86400)
    unlink = os.unlink
    failed = False

    def fail_once(path, **kwargs):
        nonlocal failed
        if Path(path).name == candidate.name and not failed:
            failed = True
            raise PermissionError("snapshot bloqueado")
        return unlink(path, **kwargs)

    monkeypatch.setattr(os, "unlink", fail_once)
    _purge_expired(store, alarm, retention_days=7)

    assert failed and candidate.is_file()
    with store._ro_conn() as conn:
        assert conn.execute("SELECT camera_id, snapshot FROM events").fetchall() == [
            ("expired_snapshot", candidate.name),
        ]
    assert store.query()["total"] == 0
    assert "expired_snapshot" not in store.export_csv()
    assert _request(cfg, f"/snapshots/{candidate.name}")[0].status == 404
    assert not (artifacts / "events.jsonl").read_bytes()

    _purge_expired(store, alarm, retention_days=7)

    assert not candidate.exists()
    with store._ro_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone() == (0,)


@pytest.mark.parametrize("fail_delete", [False, True])
def test_pending_snapshot_table_handles_duplicates_and_cleans_up(tmp_path, fail_delete):
    import sqlite3

    pending = "snapshot_pending.jpg"
    stale = "snapshot_stale.jpg"
    with closing(EventStore(str(tmp_path / "events.db"))) as store:
        store.save(_event(timestamp=1), snapshot_path=pending)
        store.save(_event(timestamp=2), snapshot_path=stale)
        with store._conn() as conn:
            conn.execute("CREATE TEMP TABLE pending_snapshots (name PRIMARY KEY)")
            conn.execute("INSERT INTO pending_snapshots VALUES (?)", (stale,))
            if fail_delete:
                conn.execute(
                    "CREATE TRIGGER deny_delete BEFORE DELETE ON events "
                    "BEGIN SELECT RAISE(ABORT, 'delete blocked'); END"
                )

        if fail_delete:
            with pytest.raises(sqlite3.IntegrityError, match="delete blocked"):
                store.purge_old(10, pending_snapshots=[pending, pending])
        else:
            assert store.purge_old(10, pending_snapshots=[pending, pending]) == 1

        with store._ro_conn() as conn:
            assert conn.execute(
                "SELECT name FROM sqlite_temp_master WHERE name = 'pending_snapshots'"
            ).fetchone() is None
            expected = [(pending,), (stale,)] if fail_delete else [(pending,)]
            assert conn.execute("SELECT snapshot FROM events ORDER BY ts").fetchall() == expected


def test_snapshot_purge_with_zero_direntry_identity(tmp_path, quiet_alarm, monkeypatch):
    import munck_safety.alarm.manager as manager

    monkeypatch.setattr(manager, "_DIR_FD_OK", False)
    alarm = AlarmManager(AlarmConfig(artifacts_dir=str(tmp_path)))
    candidate = tmp_path / "snapshots" / "snapshot_expired.jpg"
    candidate.write_bytes(b"\xff\xd8\xff")
    _backdate(candidate, 3600)
    info = candidate.stat()
    windows_stat = SimpleNamespace(
        st_dev=0, st_ino=0, st_mode=info.st_mode, st_size=info.st_size,
        st_mtime=info.st_mtime, st_mtime_ns=info.st_mtime_ns,
    )

    @contextmanager
    def scandir(path):
        assert path == candidate.parent
        yield [SimpleNamespace(name=candidate.name, stat=Mock(return_value=windows_stat))]

    monkeypatch.setattr(os, "scandir", scandir)
    alarm.purge_older_than(7200)

    assert not candidate.exists()


@pytest.mark.parametrize(
    ("path", "uri"),
    [
        (PurePosixPath("/evidence/events.db"), "file:///evidence/events.db"),
        (PureWindowsPath(r"C:\evidence\events.db"), "file:///C:/evidence/events.db"),
        (PurePosixPath("/evidence/old #?.db"), "file:///evidence/old%20%23%3F.db"),
        (PureWindowsPath(r"\\server\share\events.db"), "file:////server/share/events.db"),
        (PureWindowsPath(r"\\server\share\old #.db"), "file:////server/share/old%20%23.db"),
    ],
)
@pytest.mark.parametrize("mode", ["rw", "ro"])
def test_sqlite_uri_keeps_authority_empty_and_escapes_path(path, uri, mode):
    assert _sqlite_uri(path, mode) == f"{uri}?mode={mode}"


def test_s2_s6_migracao_nao_sobrescreve_nem_quebra_partida(tmp_path, quiet_alarm, monkeypatch):
    artifacts = tmp_path / "artifacts"
    name = "snapshot_20260101T000000000000_cam_a_INTRUSION_START.jpg"
    artifacts.mkdir(mode=0o700)
    (artifacts / "snapshots").mkdir(mode=0o700)
    (artifacts / "snapshots" / name).write_bytes(b"\xff\xd8\xffatual")
    (artifacts / name).write_bytes(b"\xff\xd8\xfflegado")

    _backdate(artifacts / name, time.time() - 10 * 86400)

    alarm = AlarmManager(AlarmConfig(artifacts_dir=str(artifacts)))
    renamed = artifacts / "snapshots" / name.replace("snapshot_", "snapshot_legacy1_", 1)
    assert (artifacts / "snapshots" / name).read_bytes() == b"\xff\xd8\xffatual"
    assert not (artifacts / name).exists()
    assert renamed.read_bytes() == b"\xff\xd8\xfflegado"
    alarm.purge_older_than(time.time() - 7 * 86400)
    assert not renamed.exists()
    assert (artifacts / "snapshots" / name).exists()

    def deny(path):
        raise PermissionError(13, "denied", str(path))

    monkeypatch.setattr(os, "scandir", deny)
    with capture_logs() as logs:
        AlarmManager(AlarmConfig(artifacts_dir=str(artifacts)))
    assert any(e["event"] == "snapshot_migration_failed" for e in logs)


def test_s4_url_malformada_nao_derruba_reconexao(monkeypatch):
    cam = CameraCapture(CameraConfig(camera_id="cam_rtsp",
                                     source="rtsp://usr_SYNTH:pw_SYNTH@[::1/live?token=tok_SYNTH",
                                     reconnect_delay_s=0.01))

    class ClosedCap:
        def isOpened(self):
            return False

    attempts = []

    def fake_capture(source):
        attempts.append(source)
        if len(attempts) >= 3:
            cam._stop_event.set()
        return ClosedCap()

    monkeypatch.setattr("munck_safety.camera.capture.cv2.VideoCapture", fake_capture)
    with capture_logs() as logs:
        cam._run()
    failures = [e for e in logs if e["event"] == "camera_open_failed"]
    assert len(attempts) == 3 and len(failures) == 3
    assert all(e["source_kind"] == "unknown" for e in failures)
    dumped = json.dumps(logs, default=str)
    for secret in SECRETS:
        assert secret not in dumped


def test_s2_s6_raiz_de_snapshots_redirecionada_e_recusada(tmp_path, quiet_alarm):
    artifacts = tmp_path / "artifacts"
    outside = tmp_path / "outside"
    outside.mkdir()
    artifacts.mkdir(mode=0o700)
    (artifacts / "snapshots").symlink_to(outside, target_is_directory=True)
    with pytest.raises(RuntimeError, match="redirecionada"):
        AlarmManager(AlarmConfig(artifacts_dir=str(artifacts)))


def test_s2_s6_raiz_trocada_por_link_depois_da_partida(dashboard):
    _, cfg, store, alarm, artifacts = dashboard
    alarm.handle(_event())
    name = store.query()["items"][0]["snapshot"]
    snaps = artifacts / "snapshots"
    moved = artifacts.parent / "moved"
    snaps.rename(moved)
    snaps.symlink_to(moved, target_is_directory=True)
    _backdate(moved / name, 0)

    resp, _ = _request(cfg, f"/snapshots/{name}")
    assert resp.status == 404
    with capture_logs() as logs:
        alarm.purge_older_than(time.time())
    assert (moved / name).exists()
    assert any(e["event"] == "snapshot_purge_failed" for e in logs)


def test_s6_pasta_de_snapshots_ausente_nao_impede_purge_do_jsonl(tmp_path, quiet_alarm):
    artifacts = tmp_path / "artifacts"
    alarm = AlarmManager(AlarmConfig(artifacts_dir=str(artifacts)))
    (artifacts / "snapshots").rmdir()
    (artifacts / "events.jsonl").write_text(
        json.dumps({"ts": "2000-01-01T00:00:00+00:00", "message": "vencido"}) + "\n",
        encoding="utf-8",
    )
    alarm.purge_older_than(time.time())
    assert (artifacts / "events.jsonl").read_text(encoding="utf-8") == ""


def test_s6_wal_bloqueado_por_leitor_e_limpo_no_ciclo_seguinte(tmp_path):
    import sqlite3
    db = tmp_path / "events.db"
    store = EventStore(str(db), retention_days=1)
    store.save(_event(message="MARCADOR_VENCIDO", timestamp=time.time() - 3 * 86400))
    reader = sqlite3.connect(str(db))
    reader.execute("BEGIN")
    reader.execute("SELECT count(*) FROM events").fetchone()
    with capture_logs() as logs:
        assert store.purge_old() == 1
    assert any(e["event"] == "wal_checkpoint_incomplete" for e in logs)
    reader.rollback()
    assert store.purge_old() == 0
    wal = Path(f"{db}-wal")
    assert not wal.exists() or b"MARCADOR_VENCIDO" not in wal.read_bytes()
    reader.close()
    store.close()
    assert not wal.exists()
    assert not Path(f"{db}-shm").exists()
    assert b"MARCADOR_VENCIDO" not in db.read_bytes()


def test_s6_pastas_e_banco_privados(tmp_path, quiet_alarm):
    artifacts = tmp_path / "artifacts"
    EventStore(str(artifacts / "events.db"))
    AlarmManager(AlarmConfig(artifacts_dir=str(artifacts)))
    assert (artifacts.stat().st_mode & 0o777) == 0o700
    assert ((artifacts / "snapshots").stat().st_mode & 0o777) == 0o700
    assert ((artifacts / "events.db").stat().st_mode & 0o777) == 0o600


@pytest.mark.skipif(os.name != "posix", reason="permissões POSIX")
@pytest.mark.parametrize("mode", [0o775, 0o770, 0o777])
def test_s6_startup_refuses_existing_nonprivate_root_before_sql(tmp_path, monkeypatch, mode):
    import munck_safety.app as app

    root = tmp_path / "evidence"
    root.mkdir()
    root.chmod(mode)
    opened = Mock()
    monkeypatch.setattr(app, "configure_logging", lambda _: None)
    monkeypatch.setattr(app, "EventStore", opened)
    with pytest.raises(RuntimeError, match="0700"):
        app.main(["--config", "config/poc-single-camera.json", "--evidence-dir", str(root)])
    opened.assert_not_called()
    assert stat.S_IMODE(root.stat().st_mode) == mode
    assert list(root.iterdir()) == []


@pytest.mark.skipif(os.name != "posix", reason="permissões POSIX")
def test_s6_startup_tightens_readable_evidence_directories(tmp_path):
    from munck_safety.alarm import prepare_evidence_dir

    root = tmp_path / "evidence"
    root.mkdir()
    root.chmod(0o755)
    snapshots = root / "snapshots"
    snapshots.mkdir()
    snapshots.chmod(0o750)
    db_root = tmp_path / "database"
    db_root.mkdir()
    db_root.chmod(0o755)

    assert prepare_evidence_dir(str(root)) == (root, snapshots)
    with closing(EventStore(str(db_root / "events.db"))) as store:
        assert store.save(_event()) > 0
    assert [stat.S_IMODE(path.stat().st_mode) for path in (root, snapshots, db_root)] == [
        0o700, 0o700, 0o700,
    ]


@pytest.mark.skipif(os.name != "posix", reason="permissões POSIX")
def test_s6_startup_accepts_inherited_setgid_without_group_access(tmp_path):
    from munck_safety._evidence import private_directory_stat
    from munck_safety.alarm import prepare_evidence_dir

    parent = tmp_path / "setgid"
    parent.mkdir()
    parent.chmod(0o2755)
    root = parent / "evidence"
    root.mkdir(mode=0o700)
    if stat.S_IMODE(root.stat().st_mode) != 0o2700:
        pytest.skip("sistema de arquivos não herdou setgid")
    assert stat.S_IMODE(private_directory_stat(root).st_mode) == 0o2700
    for path in prepare_evidence_dir(str(root)) + prepare_evidence_dir(str(parent / "new")):
        assert stat.S_IMODE(path.stat().st_mode) == 0o700


@pytest.mark.skipif(os.name != "posix", reason="permissões POSIX")
def test_s6_refuses_nonprivate_snapshot_and_separate_sqlite_directories(tmp_path):
    import sqlite3

    from munck_safety.alarm import prepare_evidence_dir

    root = tmp_path / "evidence"
    root.mkdir(mode=0o700)
    snapshots = root / "snapshots"
    snapshots.mkdir()
    snapshots.chmod(0o770)
    db_root = tmp_path / "database"
    db_root.mkdir()
    db_root.chmod(0o775)

    with pytest.raises(RuntimeError, match="0700"):
        prepare_evidence_dir(str(root))
    with pytest.raises(sqlite3.OperationalError, match="0700"):
        EventStore(str(db_root / "events.db"))
    assert stat.S_IMODE(snapshots.stat().st_mode) == 0o770
    assert stat.S_IMODE(db_root.stat().st_mode) == 0o775
    assert list(db_root.iterdir()) == []


@pytest.mark.skipif(os.name != "posix", reason="permissões POSIX")
@pytest.mark.parametrize("part", ["evidence", "ancestor"])
def test_s6_sqlite_refuses_foreign_directory_owner(tmp_path, monkeypatch, part):
    import sqlite3

    ancestor = tmp_path / "ancestor"
    root = ancestor / "evidence"
    root.mkdir(parents=True, mode=0o700)
    foreign = root if part == "evidence" else ancestor
    real_stat = Path.stat

    def other_owner(path, **kwargs):
        info = real_stat(path, **kwargs)
        if path != foreign:
            return info
        fields = list(info)
        fields[4] = os.geteuid() + 1
        return os.stat_result(fields)

    monkeypatch.setattr(Path, "stat", other_owner)
    with pytest.raises(sqlite3.OperationalError, match="0700|ancestral"):
        EventStore(str(root / "events.db"))
    assert list(root.iterdir()) == []


@pytest.mark.skipif(os.name != "posix", reason="permissões POSIX")
@pytest.mark.parametrize("mode", [0o777, 0o1777])
def test_s6_sqlite_ancestor_must_prevent_replacing_private_root(tmp_path, mode):
    import sqlite3

    ancestor = tmp_path / "shared"
    ancestor.mkdir()
    ancestor.chmod(mode)
    root = ancestor / "evidence"
    root.mkdir(mode=0o700)
    db = root / "events.db"

    if mode & stat.S_ISVTX:
        with closing(EventStore(str(db))) as store:
            assert store.save(_event()) > 0
        assert set(root.iterdir()) == {db}
    else:
        with pytest.raises(sqlite3.OperationalError, match="ancestral"):
            EventStore(str(db))
        assert list(root.iterdir()) == []


@pytest.mark.skipif(os.name != "posix", reason="permissões POSIX")
@pytest.mark.parametrize("suffix", ["", "-wal", "-shm", "-journal"])
def test_s6_sqlite_rejects_preexisting_linked_files(tmp_path, suffix):
    import sqlite3

    target = tmp_path / "outside"
    target.write_bytes(b"unchanged")
    root = tmp_path / "evidence"
    root.mkdir(mode=0o700)
    planted = root / f"events.db{suffix}"
    os.link(target, planted)
    with pytest.raises(sqlite3.OperationalError, match="inseguro"):
        EventStore(str(root / "events.db"))
    assert set(root.iterdir()) == {planted}
    assert target.read_bytes() == b"unchanged"


@pytest.mark.skipif(os.name != "posix", reason="permissões POSIX")
def test_s6_runtime_refuses_evidence_after_permissions_change(tmp_path, quiet_alarm):
    import sqlite3

    root = tmp_path / "evidence"
    with closing(EventStore(str(root / "events.db"))) as store:
        alarm = AlarmManager(AlarmConfig(artifacts_dir=str(root)), store)
        alarm.handle(_event(camera_id="before"))
        paths = {path: path.read_bytes() for path in root.iterdir() if path.is_file()}
        root.chmod(0o755)
        try:
            with pytest.raises(sqlite3.OperationalError):
                store.purge_old(time.time())
            with pytest.raises(sqlite3.OperationalError):
                store.query()
            assert alarm.handle(_event(camera_id="after")) is None
            assert {path: path.read_bytes() for path in paths} == paths
        finally:
            root.chmod(0o700)


def test_s6_leituras_ignoram_eventos_vencidos_antes_do_purge(tmp_path):
    store = EventStore(str(tmp_path / "events.db"), retention_days=1)
    store.save(_event(message="MARCADOR_VENCIDO", timestamp=time.time() - 3 * 86400),
               snapshot_path="snapshot_old_cam_a_INTRUSION_START.jpg")
    store.save(_event(message="atual"))

    page = store.query()
    assert page["total"] == 1 and page["items"][0]["message"] == "atual"
    summary = store.summary()
    assert summary["by_kind"] == {"INTRUSION_START": 1}
    assert [r["message"] for r in summary["recent"]] == ["atual"]
    assert "MARCADOR_VENCIDO" not in store.export_csv()
    assert not store.has_snapshot("snapshot_old_cam_a_INTRUSION_START.jpg")


def test_s6_purge_sem_dir_fd_remove_vencido_e_recusa_raiz_link(tmp_path, quiet_alarm, monkeypatch):
    monkeypatch.setattr("munck_safety.alarm.manager._DIR_FD_OK", False)
    artifacts = tmp_path / "artifacts"
    alarm = AlarmManager(AlarmConfig(artifacts_dir=str(artifacts)))
    snaps = artifacts / "snapshots"
    old, new = snaps / "snapshot_old_cam_a_X.jpg", snaps / "snapshot_new_cam_a_X.jpg"
    old.write_bytes(b"\xff\xd8\xff")
    new.write_bytes(b"\xff\xd8\xff")
    _backdate(old, 0)
    alarm.purge_older_than(time.time() - 3600)
    assert not old.exists() and new.exists()

    moved = tmp_path / "moved"
    snaps.rename(moved)
    snaps.symlink_to(moved, target_is_directory=True)
    _backdate(moved / new.name, 0)
    alarm.purge_older_than(time.time())
    assert (moved / new.name).exists()


@pytest.mark.parametrize("dir_fd_ok", [True, False])
def test_s2_gravacao_nao_segue_snapshots_trocada_por_link(tmp_path, quiet_alarm,
                                                          monkeypatch, dir_fd_ok):
    monkeypatch.setattr("munck_safety.alarm.manager._DIR_FD_OK", dir_fd_ok)
    artifacts = tmp_path / "artifacts"
    store = EventStore(str(artifacts / "events.db"))
    alarm = AlarmManager(AlarmConfig(artifacts_dir=str(artifacts)), store)
    alarm.handle(_event())
    saved = store.query()["items"][0]["snapshot"]
    assert (artifacts / "snapshots" / saved).read_bytes().startswith(b"\xff\xd8\xff")
    assert ((artifacts / "snapshots" / saved).stat().st_mode & 0o777) == 0o600

    outside = tmp_path / "outside"
    outside.mkdir()
    shutil.rmtree(artifacts / "snapshots")
    (artifacts / "snapshots").symlink_to(outside, target_is_directory=True)
    with capture_logs() as logs:
        alarm.handle(_event())
    assert list(outside.iterdir()) == []
    assert store.query()["items"][0]["snapshot"] is None
    assert any(e["event"] == "snapshot_error" for e in logs)


def test_s6_raiz_link_e_recusada_antes_de_abrir_o_sqlite(tmp_path, monkeypatch):
    import munck_safety.app as app
    outside = tmp_path / "outside"
    outside.mkdir()
    evidence = tmp_path / "evidence"
    evidence.symlink_to(outside, target_is_directory=True)
    opened = []
    monkeypatch.setattr(app, "configure_logging", lambda _: None)
    monkeypatch.setattr(app, "EventStore", lambda *a, **k: opened.append(a))
    with pytest.raises(RuntimeError, match="redirecionada"):
        app.main(["--config", "config/poc-single-camera.json",
                  "--evidence-dir", str(evidence)])
    assert opened == []
    assert list(outside.iterdir()) == []


def test_s6_purge_sem_dir_fd_recusa_juncao_e_tolera_erro_de_acesso(tmp_path, quiet_alarm,
                                                                   monkeypatch):
    import munck_safety.alarm.manager as manager
    monkeypatch.setattr(manager, "_DIR_FD_OK", False)
    artifacts = tmp_path / "artifacts"
    alarm = AlarmManager(AlarmConfig(artifacts_dir=str(artifacts)))
    snap = artifacts / "snapshots" / "snapshot_old_cam_a_X.jpg"
    snap.write_bytes(b"\xff\xd8\xff")
    _backdate(snap, 0)

    real_resolve = Path.resolve

    def junction_resolve(self, *a, **k):
        if self.name == "snapshots":
            return tmp_path / "elsewhere"
        return real_resolve(self, *a, **k)

    monkeypatch.setattr(Path, "resolve", junction_resolve)
    alarm.purge_older_than(time.time())
    assert snap.exists()

    def denied(_):
        raise PermissionError(13, "denied")

    monkeypatch.setattr(manager, "_is_redirected", denied)
    with capture_logs() as logs:
        alarm.purge_older_than(time.time())
    assert snap.exists()
    assert any(e["event"] == "snapshot_purge_failed" for e in logs)


def test_s6_pasta_de_evidencias_com_ponto_ponto_e_aceita(tmp_path, quiet_alarm):
    (tmp_path / "a").mkdir(mode=0o700)
    (tmp_path / "a" / "b").mkdir()
    AlarmManager(AlarmConfig(artifacts_dir=str(tmp_path / "a" / "b" / "..")))
    assert ((tmp_path / "a" / "snapshots").stat().st_mode & 0o777) == 0o700


def test_s6_pasta_canonica_segue_ponto_ponto_depois_de_link(tmp_path):
    from munck_safety.alarm import prepare_evidence_dir
    (tmp_path / "x").mkdir(mode=0o700)
    (tmp_path / "x" / "y").mkdir()
    (tmp_path / "l").symlink_to(tmp_path / "x" / "y", target_is_directory=True)
    artifacts, snapshots = prepare_evidence_dir(str(tmp_path / "l" / ".."))
    assert artifacts == (tmp_path / "x").resolve()
    assert snapshots.is_dir() and not (tmp_path / "snapshots").exists()
