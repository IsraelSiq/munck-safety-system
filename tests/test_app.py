from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

import munck_safety.app as app
from munck_safety.app import _EVENT_DB_FILENAME, _configure_evidence_dir, _parse_args
from munck_safety.camera.capture import Frame
from munck_safety.config import Config
from munck_safety.detector import PersonDetector
from munck_safety.models import EventKind, HealthStatus
from munck_safety.utils import HealthMonitor


@pytest.fixture
def poc_config() -> Config:
    path = Path(__file__).resolve().parents[1] / "config" / "poc-single-camera.json"
    return Config.from_file(path)


def test_evidence_dir_sets_artifacts_and_database(poc_config: Config) -> None:
    _configure_evidence_dir(poc_config, " ./artifacts/run-001/ ")
    normalized_dir = str(Path("artifacts") / "run-001")

    assert poc_config.alarm.artifacts_dir == normalized_dir
    assert poc_config.dashboard.db_path == str(
        Path(normalized_dir) / _EVENT_DB_FILENAME
    )


def test_evidence_dir_none_preserves_configured_paths(poc_config: Config) -> None:
    original_artifacts = poc_config.alarm.artifacts_dir
    original_database = poc_config.dashboard.db_path

    _configure_evidence_dir(poc_config, None)

    assert poc_config.alarm.artifacts_dir == original_artifacts
    assert poc_config.dashboard.db_path == original_database


def test_empty_evidence_dir_is_rejected(poc_config: Config) -> None:
    with pytest.raises(ValueError, match="--evidence-dir"):
        _configure_evidence_dir(poc_config, " ")


def test_cli_parses_evidence_dir() -> None:
    args = _parse_args(["--evidence-dir", "artifacts/run-001"])

    assert args.evidence_dir == "artifacts/run-001"


def test_cli_rejects_empty_evidence_dir(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        _parse_args(["--evidence-dir", "  "])
    assert "--evidence-dir" in capsys.readouterr().err


def test_main_wires_evidence_dir_to_components(
    poc_config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    evidence_dir = "artifacts/integration-run/"
    normalized_dir = str(Path("artifacts") / "integration-run")
    observed: dict[str, str] = {}
    store = Mock()
    dashboard = Mock()
    alarm = Mock()

    monkeypatch.setattr(
        app.Config, "from_file", classmethod(lambda cls, _: poc_config), raising=True
    )
    monkeypatch.setattr(app, "configure_logging", lambda _: None)

    def make_store(path: str, retention_days: int) -> Mock:
        observed["store_path"] = path
        return store

    def make_dashboard(_, cfg, artifacts_dir: str) -> Mock:
        observed["dashboard_artifacts"] = artifacts_dir
        return dashboard

    def make_alarm(cfg, store) -> Mock:
        observed["alarm_artifacts"] = cfg.artifacts_dir
        return alarm

    monkeypatch.setattr(app, "EventStore", make_store)
    monkeypatch.setattr(app, "DashboardServer", make_dashboard)
    monkeypatch.setattr(app, "AlarmManager", make_alarm)
    monkeypatch.setattr(app, "HealthMonitor", lambda *args, **kwargs: Mock())
    monkeypatch.setattr(app, "RulesEngine", lambda *args, **kwargs: Mock())
    monkeypatch.setattr(app, "PersonDetector", lambda **kwargs: Mock(available=True))
    monkeypatch.setattr(app, "PPEMonitor", lambda *args, **kwargs: Mock())
    monkeypatch.setattr(app, "CameraCapture", lambda *args, **kwargs: Mock())

    def stop_before_loop(sig, handler) -> None:
        if sig == app.signal.SIGINT:
            handler(sig, None)

    monkeypatch.setattr(app.signal, "signal", stop_before_loop)

    assert app.main(["--config", "unused.json", "--evidence-dir", evidence_dir]) == 0
    assert observed == {
        "store_path": str(Path(normalized_dir) / _EVENT_DB_FILENAME),
        "dashboard_artifacts": normalized_dir,
        "alarm_artifacts": normalized_dir,
    }


def _run_scripted_main(
    config: Config, monkeypatch: pytest.MonkeyPatch, script: list[str]
) -> tuple[list[tuple[int, EventKind]], list[tuple[str, HealthStatus]]]:
    """Roda `app.main` com um frame por item do script: "person", "error" ou "empty".

    Retorna os eventos, com o índice do frame em que ocorreram, e os status de
    saúde, rotulados com o item do script.
    """
    step = {"index": -1}
    handlers: dict = {}
    timeline: list[tuple[int, EventKind]] = []
    statuses: list[tuple[str, HealthStatus]] = []

    person = SimpleNamespace(boxes=[SimpleNamespace(
        id=_scalar(7), conf=_scalar(0.9),
        xyxy=[SimpleNamespace(tolist=lambda: [600.0, 300.0, 680.0, 600.0])],
    )])

    class ScriptedModel:
        def track(self, frame, **kwargs):
            outcome = script[step["index"]]
            if outcome == "error":
                raise ValueError("Invalid CUDA 'device=99' requested.")
            return [person] if outcome == "person" else []

    class ScriptedCapture:
        def __init__(self, cam_cfg, on_health_change) -> None:
            self._camera_id = cam_cfg.camera_id

        def start(self) -> None: ...
        def stop(self) -> None: ...

        def get_frame(self, timeout: float):
            step["index"] += 1
            if step["index"] >= len(script):
                handlers[app.signal.SIGINT](app.signal.SIGINT, None)
                return None
            return Frame(self._camera_id, np.zeros((720, 1280, 3), np.uint8),
                         time.monotonic())

    class RecordingHealthMonitor(HealthMonitor):
        def tick(self, *args, **kwargs):
            health = super().tick(*args, **kwargs)
            if 0 <= step["index"] < len(script):
                statuses.append((script[step["index"]], health.status))
            return health

    alarm = Mock()
    alarm.handle.side_effect = lambda event: timeline.append((step["index"], event.kind))
    monkeypatch.setattr(
        app.Config, "from_file", classmethod(lambda cls, _: config), raising=True
    )
    monkeypatch.setattr(app, "configure_logging", lambda _: None)
    monkeypatch.setattr(app, "EventStore", lambda *args, **kwargs: Mock())
    monkeypatch.setattr(app, "DashboardServer", lambda *args, **kwargs: Mock())
    monkeypatch.setattr(app, "AlarmManager", lambda *args, **kwargs: alarm)
    monkeypatch.setattr(app, "HealthMonitor", RecordingHealthMonitor)
    monkeypatch.setattr(app, "CameraCapture", ScriptedCapture)
    monkeypatch.setattr(PersonDetector, "_load_model", lambda self, path: ScriptedModel())
    monkeypatch.setattr(app.signal, "signal", lambda sig, handler: handlers.update({sig: handler}))

    assert app.main(["--config", "unused.json", "--operation-active"]) == 0
    return [(i, kind) for i, kind in timeline if 0 <= i < len(script)], statuses


SAFETY_KINDS = (EventKind.INTRUSION_START, EventKind.INTRUSION_END, EventKind.MODEL_UNAVAILABLE)


def test_inference_failures_do_not_clear_intrusion(
    poc_config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pessoa entra, inferência falha por M frames, depois cena vazia real."""
    hysteresis = poc_config.rules.hysteresis_frames
    script = (
        ["person"] * poc_config.rules.confirmation_frames
        + ["error"] * hysteresis
        + ["empty"] * hysteresis
    )
    poc_config.health.heartbeat_interval_s = 0.0

    timeline, statuses = _run_scripted_main(poc_config, monkeypatch, script)

    safety = [(i, k) for i, k in timeline if k in SAFETY_KINDS]
    assert [(script[i], k) for i, k in safety] == [
        ("person", EventKind.INTRUSION_START),
        ("error", EventKind.MODEL_UNAVAILABLE),
        ("empty", EventKind.INTRUSION_END),
    ]
    assert safety[-1][0] == len(script) - 1
    assert {s for outcome, s in statuses if outcome == "error"} == {HealthStatus.FAILED}
    assert {s for outcome, s in statuses if outcome == "empty"} == {HealthStatus.OK}


def test_inference_failure_between_heartbeats_is_reported(
    poc_config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Falha que se recupera antes do próximo heartbeat ainda gera MODEL_UNAVAILABLE."""
    poc_config.health.heartbeat_interval_s = 3600.0

    timeline, _ = _run_scripted_main(poc_config, monkeypatch, ["empty", "error", "empty"])

    assert (1, EventKind.MODEL_UNAVAILABLE) in timeline


def _scalar(value: float) -> SimpleNamespace:
    """Imita um tensor escalar do ultralytics (`.item()`)."""
    return SimpleNamespace(item=lambda: value)
