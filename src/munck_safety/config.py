"""
Configuração do sistema via arquivo JSON validado por Pydantic.

Uso:
    cfg = Config.from_file("config/example.json")
"""
from __future__ import annotations

import ipaddress
import json
from collections import Counter
from pathlib import Path
from typing import Annotated, Optional

from pydantic import BaseModel, Field, field_validator, model_validator


class ZonePoint(BaseModel):
    x: Annotated[float, Field(ge=0.0, le=1.0)]
    y: Annotated[float, Field(ge=0.0, le=1.0)]


class ZoneConfig(BaseModel):
    zone_id: str
    camera_id: str
    label: str = "zona"
    points: list[ZonePoint]
    level: str = "critical"   # "attention" | "critical"

    @field_validator("points")
    @classmethod
    def _min_points(cls, v: list[ZonePoint]) -> list[ZonePoint]:
        if len(v) < 3:
            raise ValueError("Uma zona precisa de ao menos 3 pontos.")
        return v

    @field_validator("level")
    @classmethod
    def _valid_level(cls, v: str) -> str:
        if v not in ("attention", "critical"):
            raise ValueError("level deve ser 'attention' ou 'critical'.")
        return v


class CameraConfig(BaseModel):
    camera_id: str
    source: str
    width: int = 1280
    height: int = 720
    fps: int = 15
    reconnect_delay_s: float = 5.0
    max_failures: int = 10


class DetectorConfig(BaseModel):
    model_path: str = "yolo11n.pt"
    confidence_threshold: float = 0.45
    iou_threshold: float = 0.5
    device: str = "cpu"
    classes: list[int] = Field(default_factory=lambda: [0])


class RulesConfig(BaseModel):
    confirmation_frames: int = 3
    cooldown_s: float = 10.0
    hysteresis_frames: int = 5


class AlarmConfig(BaseModel):
    sound_file: Optional[str] = None
    volume: float = 1.0
    artifacts_dir: str = "artifacts"
    save_snapshots: bool = True
    disk_min_free_mb: float = 500.0


class HealthConfig(BaseModel):
    heartbeat_interval_s: float = 10.0
    camera_timeout_s: float = 5.0



# ---------------------------------------------------------------------------
# Fase 2 — Configuração de EPI
# ---------------------------------------------------------------------------

class PPEZoneConfig(BaseModel):
    """EPIs exigidos por zona. Ausência implica zona sem requisito de EPI."""
    zone_id: str
    required_ppe: list[str]                    # valores de PPEItem enum
    confirmation_window_s: float = 5.0        # janela para confirmar ausência
    cooldown_s: float = 30.0                   # cooldown entre violações do mesmo track


class PPEDetectorConfig(BaseModel):
    model_path: str = "yolo11n-ppe.pt"        # modelo especializado em EPI
    confidence_threshold: float = 0.40
    device: str = "cpu"
    enabled: bool = False                      # desabilitado até modelo disponível


class DashboardConfig(BaseModel):
    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = 8080
    retention_days: int = Field(30, ge=1)     # retenção de eventos, snapshots e JSONL
    db_path: str = "artifacts/events.db"      # SQLite
    page_size: int = 50
    allow_operation_toggle: bool = False      # opt-in explícito (ex.: perfil demo)

    @model_validator(mode="after")
    def _loopback_only(self) -> DashboardConfig:
        # O dashboard não tem autenticação nem TLS: ativo, só pode escutar em loopback.
        if self.enabled and not _is_loopback(self.host):
            raise ValueError(
                f"dashboard.host '{self.host}' não é loopback. O dashboard não tem "
                "autenticação nem TLS; use 127.0.0.1 ou localhost."
            )
        return self


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.IPv4Address(host).is_loopback
    except ValueError:
        return False


def _duplicates(ids: list[str]) -> list[str]:
    return [i for i, n in Counter(ids).items() if n > 1]


class Config(BaseModel):
    cameras: list[CameraConfig]
    zones: list[ZoneConfig]
    detector: DetectorConfig = Field(default_factory=DetectorConfig)
    rules: RulesConfig = Field(default_factory=RulesConfig)
    alarm: AlarmConfig = Field(default_factory=AlarmConfig)
    health: HealthConfig = Field(default_factory=HealthConfig)
    log_level: str = "INFO"
    ppe_zones: list[PPEZoneConfig] = Field(default_factory=list)
    ppe_detector: PPEDetectorConfig = Field(default_factory=PPEDetectorConfig)
    dashboard: DashboardConfig = Field(default_factory=DashboardConfig)

    @model_validator(mode="after")
    def _validate_unique_ids(self) -> Config:
        dup_cameras = _duplicates([c.camera_id for c in self.cameras])
        if dup_cameras:
            raise ValueError(
                f"camera_id repetido em 'cameras': {', '.join(dup_cameras)}. "
                "Cada camera precisa de um camera_id unico."
            )

        dup_zones = _duplicates([z.zone_id for z in self.zones])
        if dup_zones:
            raise ValueError(
                f"zone_id repetido em 'zones': {', '.join(dup_zones)}. "
                "Cada zona precisa de um zone_id unico, mesmo em cameras "
                "diferentes; use 'label' para repetir o nome exibido."
            )
        return self

    @model_validator(mode="after")
    def _validate_zone_cameras(self) -> "Config":
        known = {c.camera_id for c in self.cameras}
        for z in self.zones:
            if z.camera_id not in known:
                raise ValueError(
                    f"Zona '{z.zone_id}' referencia camera_id '{z.camera_id}' "
                    "que nao existe na lista de cameras."
                )

        zone_ids = {z.zone_id for z in self.zones}
        for pz in self.ppe_zones:
            if pz.zone_id not in zone_ids:
                raise ValueError(
                    f"Zona de EPI '{pz.zone_id}' nao corresponde a nenhuma "
                    "zona configurada."
                )
        return self

    @classmethod
    def from_file(cls, path: str | Path) -> "Config":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.model_validate(data)

    @classmethod
    def from_dict(cls, data: dict) -> "Config":
        return cls.model_validate(data)
