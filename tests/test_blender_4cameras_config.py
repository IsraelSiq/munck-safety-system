"""Valida a configuração e o manifesto SHA-256 da simulação com 4 vídeos do Blender."""
from __future__ import annotations

import re
from pathlib import Path

from munck_safety.config import Config

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = REPO_ROOT / "config" / "blender_4cameras.json"
CHECKSUMS_PATH = REPO_ROOT / "scripts" / "blender-4cameras-checksums.txt"
SHA256_LINE_RE = re.compile(r"^[0-9a-f]{64}  (.+)$")


def test_blender_4cameras_config_is_valid() -> None:
    cfg = Config.from_file(CONFIG_PATH)

    assert len(cfg.cameras) == 4
    expected_cams = {"cam_frente_esq", "cam_frente_dir", "cam_tras_esq", "cam_tras_dir"}
    assert {c.camera_id for c in cfg.cameras} == expected_cams

    zones_by_cam: dict[str, set[str]] = {cid: set() for cid in expected_cams}
    for zone in cfg.zones:
        zones_by_cam[zone.camera_id].add(zone.level)
    for levels in zones_by_cam.values():
        assert levels == {"attention", "critical"}

    assert cfg.dashboard.enabled is True
    assert cfg.dashboard.host == "127.0.0.1"
    assert cfg.dashboard.port == 8080
    assert cfg.dashboard.allow_operation_toggle is True
    assert all(c.loop is True for c in cfg.cameras)
    assert cfg.alarm.save_snapshots is True
    assert cfg.ppe_detector.enabled is False


def test_blender_checksums_match_config_sources() -> None:
    cfg = Config.from_file(CONFIG_PATH)
    checksum_paths: set[str] = set()
    for raw_line in CHECKSUMS_PATH.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = SHA256_LINE_RE.match(line)
        assert match is not None, f"Linha inválida no manifesto SHA-256: {line}"
        checksum_paths.add(match.group(1))

    assert checksum_paths == {cam.source for cam in cfg.cameras}
