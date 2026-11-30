"""Replay synchronously decoded, constant-frame-rate videos on a shared video clock."""

from __future__ import annotations

import argparse
import json
import math
from contextlib import ExitStack
from dataclasses import astuple
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2
import torch

from munck_safety.config import Config
from munck_safety.detector import PersonDetector
from munck_safety.models import SafetyEvent
from munck_safety.rules.engine import RulesEngine


def run_replay(
    config: Config,
    video_dir: Path,
    weights: Path,
    output: Path,
    *,
    imgsz: int = 640,
    threads: int = 1,
) -> int:
    if not config.cameras:
        raise ValueError("O replay requer pelo menos uma câmera.")
    if imgsz < 32 or imgsz % 32 or threads < 1:
        raise ValueError("imgsz deve ser múltiplo positivo de 32; threads deve ser positivo.")
    if not weights.is_file():
        raise ValueError(f"Peso local não encontrado: {weights}")

    fps = config.cameras[0].fps
    if fps <= 0 or any(camera.fps != fps for camera in config.cameras):
        raise ValueError("Todas as câmeras devem ter o mesmo FPS positivo.")

    with ExitStack() as stack:
        captures = []
        frame_counts = set()
        for camera in config.cameras:
            source = video_dir / camera.source
            if not source.is_file():
                raise ValueError(f"Vídeo local não encontrado: {source}")
            capture = cv2.VideoCapture(str(source))
            stack.callback(capture.release)
            if not capture.isOpened():
                raise ValueError(f"Não foi possível abrir o vídeo: {source}")
            if not math.isclose(capture.get(cv2.CAP_PROP_FPS), fps, abs_tol=0.001):
                raise ValueError(f"FPS do vídeo não corresponde à configuração: {source}")
            frame_counts.add(int(capture.get(cv2.CAP_PROP_FRAME_COUNT)))
            captures.append(capture)

        if len(frame_counts) != 1 or min(frame_counts) <= 0:
            raise ValueError("Os vídeos devem ter a mesma contagem positiva de quadros.")
        frame_count = frame_counts.pop()
        torch.set_num_threads(threads)
        torch.manual_seed(0)
        detector = PersonDetector(
            str(weights),
            confidence=config.detector.confidence_threshold,
            iou=config.detector.iou_threshold,
            device="cpu",
            imgsz=imgsz,
        )
        if not detector.available:
            raise ValueError("Detector de pessoas indisponível.")

        output.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=output) as scratch:
            events_path = Path(scratch) / "events.jsonl"
            detections_path = Path(scratch) / "detections.jsonl"
            frame_idx, pts_s = 0, 0.0
            events: list[SafetyEvent] = []
            engine = RulesEngine(config.rules, config.zones, events.append, clock=lambda: pts_s)
            engine.operation_active = True
            with events_path.open("w", encoding="utf-8") as event_file, detections_path.open(
                "w", encoding="utf-8",
            ) as detection_file:
                for frame_idx in range(frame_count):
                    pts_s = frame_idx / fps
                    for camera, capture in zip(config.cameras, captures, strict=True):
                        location = f"{camera.camera_id}/{frame_idx}"
                        success, image = capture.read()
                        if not success or image is None:
                            raise ValueError(f"Falha de decodificação: {location}")
                        if image.shape[:2] != (camera.height, camera.width):
                            raise ValueError(f"Resolução incorreta: {location}")
                        tracks = detector.detect(image, camera.camera_id)
                        if tracks is None:
                            raise ValueError(f"Falha na inferência: {location}")
                        engine.process(tracks, camera.camera_id)
                        record = {
                            "frame_idx": frame_idx,
                            "pts_s": pts_s,
                            "camera_id": camera.camera_id,
                            "detections": [
                                {
                                    "track_id": track.track_id,
                                    "bbox": astuple(track.bbox),
                                    "confidence": track.confidence,
                                }
                                for track in tracks
                            ],
                        }
                        detection_file.write(json.dumps(record) + "\n")
                        for event in events:
                            row = {
                                "frame_idx": frame_idx,
                                "pts_s": pts_s,
                                "kind": event.kind.value,
                                "severity": event.severity.value,
                                "camera_id": event.camera_id,
                                "track_id": event.track_id,
                                "zone_id": event.zone_id,
                            }
                            event_file.write(json.dumps(row) + "\n")
                        events.clear()
                if any(capture.read()[0] for capture in captures):
                    raise ValueError("Vídeo tem mais quadros do que os metadados indicam.")
            for path in (events_path, detections_path):
                path.replace(output / path.name)
    return frame_count


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--weights", type=Path, help="Peso local; padrão: detector.model_path.")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--threads", type=int, default=1)
    args = parser.parse_args(argv)
    try:
        config = Config.from_file(args.config)
        count = run_replay(
            config, args.config.parent, args.weights or Path(config.detector.model_path),
            args.output, imgsz=args.imgsz, threads=args.threads,
        )
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"Replay concluído: {count} quadros por câmera; saída em {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
