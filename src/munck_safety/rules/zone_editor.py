"""Polígonos calibrados no dashboard, separados do perfil de instalação."""
from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock

from shapely.geometry import Polygon

from munck_safety.config import Config, ZoneConfig, ZonePoint
from munck_safety.logging_cfg import get_logger
from munck_safety.rules.engine import RulesEngine

log = get_logger(__name__)

MAX_ZONE_POINTS = 64
_LEVEL_LABELS = {"attention": "N1 — Atenção", "critical": "N2 — Perigo"}
_URL_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]+:")


def _source_fingerprint(source: str) -> str:
    try:
        int(source)
    except ValueError:
        if not _URL_SCHEME.match(source):
            path = Path(source)
            try:
                path = path.absolute()
                source = str(path.resolve())
            except (OSError, RuntimeError):
                source = str(path)
    return sha256(os.fsencode(source)).hexdigest()


class ZoneConflict(ValueError):
    def __init__(self, current: ZoneConfig) -> None:
        super().__init__("A zona mudou desde a abertura do editor.")
        self.current = current


class ZoneEditor:
    def __init__(self, cfg: Config, profile: Path, directory: Path, engine: RulesEngine) -> None:
        profile_id = sha256(os.fsencode(profile.resolve())).hexdigest()
        self._path = directory / f"zone-overrides-{profile_id}.json"
        self._engine = engine
        self._lock = Lock()
        self._cameras: dict[str, dict[str, ZoneConfig]] = {
            cam.camera_id: {} for cam in cfg.cameras
        }
        self._sources = {cam.camera_id: _source_fingerprint(cam.source) for cam in cfg.cameras}
        zone_ids = {zone.zone_id for zone in cfg.zones}
        for zone in cfg.zones:
            self._cameras[zone.camera_id][zone.zone_id] = zone
        for camera_id, zones in self._cameras.items():
            levels = {zone.level for zone in zones.values()}
            for level, label in _LEVEL_LABELS.items():
                if level in levels:
                    continue
                zone_id = f"{camera_id}_{level}"
                while zone_id in zone_ids:
                    zone_id += "_"
                zone_ids.add(zone_id)
                zones[zone_id] = ZoneConfig.model_construct(
                    zone_id=zone_id, camera_id=camera_id, label=label, level=level, points=[]
                )
        self._records, self._overrides = self._load()
        for zones in self._overrides.values():
            for zone in zones.values():
                engine.replace_zone(zone)

    def has_camera(self, camera_id: str) -> bool:
        return camera_id in self._cameras

    def get(self, camera_id: str) -> list[dict]:
        with self._lock:
            return [
                self._overrides.get(camera_id, {}).get(zone_id, zone).model_dump()
                for zone_id, zone in self._cameras[camera_id].items()
            ]

    def save(
        self, camera_id: str, payload: object,
        *, expected_points: list[object] | None = None,
        record_change: Callable[[ZoneConfig, ZoneConfig], None] | None = None,
    ) -> dict:
        zones = self._cameras[camera_id]
        if not isinstance(payload, dict) or payload.keys() != {"zone_id", "points"}:
            raise ValueError("Informe a zona e os vértices.")
        zone_id = payload["zone_id"]
        if not isinstance(zone_id, str) or zone_id not in zones:
            raise ValueError("Zona inválida para esta câmera.")
        edited = self._with_points(zones[zone_id], payload["points"])
        with self._lock:
            previous = self._overrides.get(camera_id, {})
            old = previous.get(zone_id, zones[zone_id])
            if expected_points is not None and expected_points != old.model_dump()["points"]:
                raise ZoneConflict(old)
            if edited != old:
                updated = {**previous, zone_id: edited}
                record = {
                    "source_fingerprint": self._sources[camera_id],
                    "zones": {
                        zid: [point.model_dump() for point in zone.points]
                        for zid, zone in updated.items()
                    },
                }
                records = {**self._records, camera_id: record}
                had_file = self._path.exists()
                self._write(records)
                try:
                    if record_change is not None:
                        record_change(old, edited)
                except Exception:
                    if had_file:
                        self._write(self._records)
                    else:
                        self._path.unlink()
                    raise
                self._engine.replace_zone(edited)
                self._records = records
                self._overrides[camera_id] = updated
        return edited.model_dump()

    @staticmethod
    def area(zone: ZoneConfig) -> float:
        return Polygon([(p.x, p.y) for p in zone.points]).area

    def _load(self) -> tuple[dict[str, object], dict[str, dict[str, ZoneConfig]]]:
        try:
            if self._path.is_symlink():
                raise ValueError("arquivo de calibração é um link")
            if not self._path.exists():
                return {}, {}
            if not self._path.is_file():
                raise ValueError("caminho da calibração não é um arquivo")
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("calibração inválida")
            overrides = {}
            for camera_id, entry in data.items():
                if not self.has_camera(camera_id):
                    log.warning("zone_override_stale", camera_id=camera_id)
                    continue
                if not isinstance(entry, dict):
                    raise ValueError("calibração inválida")
                if entry.get("source_fingerprint") != self._sources[camera_id]:
                    continue
                zones = entry.get("zones")
                if not isinstance(zones, dict):
                    raise ValueError("calibração inválida")
                camera_zones = self._cameras[camera_id]
                for zone_id, points in zones.items():
                    if zone_id not in camera_zones:
                        log.warning("zone_override_stale", camera_id=camera_id, zone_id=zone_id)
                        continue
                    overrides.setdefault(camera_id, {})[zone_id] = self._with_points(
                        camera_zones[zone_id], points
                    )
            return data, overrides
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"Não foi possível carregar {self._path.name}: {exc}") from exc

    def _write(self, data: dict[str, object]) -> None:
        temp_path = None
        try:
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self._path.parent, delete=False
            ) as tmp:
                temp_path = Path(tmp.name)
                json.dump(data, tmp, allow_nan=False)
                tmp.flush()
                os.fsync(tmp.fileno())
            temp_path.replace(self._path)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

    @staticmethod
    def _with_points(zone: ZoneConfig, data: object) -> ZoneConfig:
        if not isinstance(data, list) or not 3 <= len(data) <= MAX_ZONE_POINTS:
            raise ValueError(f"Use de 3 a {MAX_ZONE_POINTS} vértices.")
        points = []
        for point in data:
            if not isinstance(point, dict) or point.keys() != {"x", "y"}:
                raise ValueError("Cada vértice precisa de x e y.")
            x, y = point["x"], point["y"]
            if not all(type(v) in (int, float) and 0 <= v <= 1 for v in (x, y)):
                raise ValueError("As coordenadas devem estar entre 0 e 1.")
            points.append((x, y))
        polygon = Polygon(points)
        if len(set(points)) != len(points) or not polygon.is_valid or polygon.area == 0:
            raise ValueError("Desenhe um polígono sem vértices repetidos ou cruzamentos.")
        return zone.model_copy(update={"points": [ZonePoint(x=x, y=y) for x, y in points]})
