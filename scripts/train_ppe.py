"""Fine-tune YOLO11n on the Ultralytics Construction-PPE dataset."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from ultralytics import YOLO

PPE_CLASSES = [0, 2, 6, 11]  # helmet, vest, no_helmet, no_vest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path, help="Official construction-ppe.zip archive")
    parser.add_argument("--base", type=Path, default=Path("models/yolo11n.pt"))
    parser.add_argument("--project", type=Path, default=Path("models/ppe-runs"))
    parser.add_argument("--epochs", type=int, default=8)
    parser.add_argument("--imgsz", type=int, default=384)
    parser.add_argument("--batch", type=int, default=8)
    parser.add_argument("--device", default="cpu")
    args = parser.parse_args()
    options = {
        "data": str(args.dataset.resolve(strict=True)),
        "classes": PPE_CLASSES,
        "imgsz": args.imgsz,
        "batch": args.batch,
        "device": args.device,
        "workers": 0,
        "project": str(args.project.resolve()),
    }

    model = YOLO(str(args.base.resolve(strict=True)))
    model.train(
        **options,
        name="train",
        epochs=args.epochs,
        seed=42,
        deterministic=True,
        optimizer="AdamW",
        lr0=0.001,
        close_mosaic=2,
    )
    best = model.trainer.best
    metrics = YOLO(str(best)).val(**options, name="val", plots=False)
    report = {
        "weights": str(best),
        "mAP50": float(metrics.box.map50),
        "mAP50-95": float(metrics.box.map),
        "classes": metrics.summary(),
    }
    (best.parents[1] / "metrics.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
