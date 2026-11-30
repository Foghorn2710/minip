"""Train Clippng's temporal highlight model on videos that still exist locally.

Run from project root:
    python -m app.ml.train_mrhisum
Optional clean cache:
    set CLIPPNG_REBUILD_CACHE=1
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

import h5py
import numpy as np
import torch
import torch.nn as nn
import whisper
from sklearn.metrics import average_precision_score

from app.config import WHISPER_MODEL_NAME, ensure_ffmpeg_on_path
from app.ml.features import FEATURE_VERSION, extract_multimodal_features
from app.ml.model import FEATURE_NAMES, MRHiSumHighlightNet

ROOT = Path(".")
DATA_DIR = ROOT / "data"
VIDEO_DIR = DATA_DIR / "mrhisum_videos"
MANIFEST_PATH = DATA_DIR / "mrhisum_manifest.json"
H5_PATH = DATA_DIR / "mr_hisum.h5"
CACHE_PATH = DATA_DIR / "mrhisum_features_cache_v2.npz"
MODEL_PATH = Path("app/ml/mrhisum_highlight_net.pt")
REPORT_PATH = Path("app/ml/training_report.json")
SEED = 42
EPOCHS = 60
LR = 2e-4


def compute_mrhisum_map(gt_scores: np.ndarray, pred_scores: np.ndarray,
                        seg_len: int = 5) -> tuple[float, float]:
    n = min(len(gt_scores), len(pred_scores))
    n_segments = n // seg_len
    if n_segments < 3:
        return 0.0, 0.0
    gt = np.asarray(gt_scores[:n_segments * seg_len]).reshape(n_segments, seg_len).mean(1)
    pred = np.asarray(pred_scores[:n_segments * seg_len]).reshape(n_segments, seg_len).mean(1)

    def ap_at_fraction(fraction: float) -> float:
        k = max(1, int(round(len(gt) * fraction)))
        labels = np.zeros(len(gt), dtype=np.int32)
        labels[np.argsort(gt)[-k:]] = 1
        return float(average_precision_score(labels, pred))

    return ap_at_fraction(0.50), ap_at_fraction(0.15)


def _load_manifest() -> list[dict]:
    with MANIFEST_PATH.open(encoding="utf-8") as f:
        manifest = json.load(f)

    # The manifest may still list the old 86. Only train on files that exist now.
    available = {p.stem: p for p in VIDEO_DIR.glob("*") if p.suffix.lower() in {".mp4", ".mkv", ".webm"}}
    selected = []
    seen = set()
    for item in manifest:
        vid = str(item["video_id"])
        path = available.get(vid)
        if path is None or vid in seen:
            continue
        item = dict(item)
        item["video_path"] = str(path)
        selected.append(item)
        seen.add(vid)
    if len(selected) < 10:
        raise RuntimeError(
            f"Only {len(selected)} manifest videos have local video files; "
            "check data/mrhisum_videos and data/mrhisum_manifest.json."
        )
    print(f"Found {len(selected)} manifest videos with local files.")
    return selected


def build_feature_cache() -> list[dict]:
    ensure_ffmpeg_on_path()
    manifest = _load_manifest()
    rebuild = os.getenv("CLIPPNG_REBUILD_CACHE", "0") == "1"

    cached: dict[str, np.ndarray] = {}
    if CACHE_PATH.exists() and not rebuild:
        with np.load(CACHE_PATH, allow_pickle=False) as loaded:
            if "__feature_version__" in loaded.files:
                version = str(loaded["__feature_version__"].item())
                if version == FEATURE_VERSION:
                    cached = {k: loaded[k] for k in loaded.files if k != "__feature_version__"}
                else:
                    print(f"Cache version {version} != {FEATURE_VERSION}; rebuilding.")
            else:
                print("Legacy cache has no feature version; rebuilding.")

    h5 = h5py.File(H5_PATH, "r")
    whisper_model = whisper.load_model(WHISPER_MODEL_NAME)
    tmp_dir = Path(tempfile.mkdtemp(prefix="clippng_audio_"))
    samples: list[dict] = []
    new_cache: dict[str, np.ndarray] = {}

    try:
        for index, item in enumerate(manifest, start=1):
            vid = item["video_id"]
            x_key, y_key = f"{vid}_X", f"{vid}_y"

            # Cached entries are reusable only for currently existing videos and this feature version.
            if x_key in cached and y_key in cached:
                feats, gt = cached[x_key], cached[y_key]
            else:
                video_path = item["video_path"]
                audio_path = tmp_dir / f"{vid}.wav"
                subprocess.run(
                    ["ffmpeg", "-y", "-i", video_path, "-vn", "-acodec",
                     "pcm_s16le", "-ar", "16000", "-ac", "1", str(audio_path)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
                )
                transcript = whisper_model.transcribe(str(audio_path), fp16=False)
                segments = [
                    {"start": float(s.get("start", 0.0)),
                     "end": float(s.get("end", 0.0)),
                     "text": str(s.get("text", "")).strip()}
                    for s in transcript.get("segments", [])
                ]
                feats, _ = extract_multimodal_features(video_path, str(audio_path), segments)
                gt = np.asarray(h5[vid]["gtscore"], dtype=np.float32).reshape(-1)
                try:
                    audio_path.unlink()
                except FileNotFoundError:
                    pass

            # Do not silently align by array truncation if arrays differ substantially.
            if feats.ndim != 2 or feats.shape[1] != len(FEATURE_NAMES):
                print(f"SKIP {vid}: invalid feature shape {feats.shape}")
                continue
            if len(feats) == 0 or len(gt) == 0:
                print(f"SKIP {vid}: empty features or labels")
                continue
            length_gap = abs(len(feats) - len(gt))
            if length_gap > 2:
                print(
                    f"SKIP {vid}: feature/label lengths differ "
                    f"({len(feats)} vs {len(gt)}); inspect timestamp convention."
                )
                continue
            t_len = min(len(feats), len(gt))
            feats = np.asarray(feats[:t_len], dtype=np.float32)
            gt = np.clip(np.asarray(gt[:t_len], dtype=np.float32), 0.0, 1.0)

            if not np.isfinite(feats).all() or not np.isfinite(gt).all():
                print(f"SKIP {vid}: NaN/Inf found")
                continue

            new_cache[x_key], new_cache[y_key] = feats, gt
            samples.append({"video_id": vid, "youtube_id": item.get("youtube_id", ""),
                            "X": feats, "y": gt})
            print(f"[{index}/{len(manifest)}] {vid}: {len(gt)} seconds")

    finally:
        h5.close()
        for p in tmp_dir.glob("*"):
            try:
                p.unlink()
            except OSError:
                pass
        try:
            tmp_dir.rmdir()
        except OSError:
            pass

    np.savez_compressed(CACHE_PATH, __feature_version=np.array(FEATURE_VERSION), **new_cache)
    print(f"Saved clean cache for {len(samples)} videos: {CACHE_PATH}")
    return samples


def _evaluate(model: nn.Module, samples: list[dict]) -> dict:
    model.eval()
    maes, mses, pearsons, map50s, map15s = [], [], [], [], []
    with torch.no_grad():
        for sample in samples:
            x = torch.tensor(sample["X"], dtype=torch.float32)
            y = sample["y"]
            pred = model(x).cpu().numpy()
            n = min(len(pred), len(y))
            pred, y = pred[:n], y[:n]
            maes.append(float(np.mean(np.abs(pred - y))))
            mses.append(float(np.mean((pred - y) ** 2)))
            if np.std(pred) > 1e-8 and np.std(y) > 1e-8:
                pearsons.append(float(np.corrcoef(pred, y)[0, 1]))
            ap50, ap15 = compute_mrhisum_map(y, pred)
            map50s.append(ap50)
            map15s.append(ap15)
    return {
        "mse": float(np.mean(mses)) if mses else 0.0,
        "mae": float(np.mean(maes)) if maes else 0.0,
        "pearson_r": float(np.mean(pearsons)) if pearsons else 0.0,
        "map50": float(np.mean(map50s)) if map50s else 0.0,
        "map15": float(np.mean(map15s)) if map15s else 0.0,
    }


def train() -> None:
    started = time.perf_counter()
    torch.manual_seed(SEED)
    np.random.seed(SEED)

    samples = build_feature_cache()
    if len(samples) < 10:
        raise RuntimeError(f"Need at least 10 valid videos, got {len(samples)}")

    rng = np.random.default_rng(SEED)
    order = rng.permutation(len(samples))
    n_val = max(2, int(round(len(samples) * 0.2)))
    val_ids = set(order[:n_val].tolist())
    train_samples = [s for i, s in enumerate(samples) if i not in val_ids]
    val_samples = [s for i, s in enumerate(samples) if i in val_ids]
    print(f"Split: {len(train_samples)} train videos / {len(val_samples)} validation videos")

    model = MRHiSumHighlightNet(in_dim=len(FEATURE_NAMES))
    optimizer = torch.optim.AdamW(model.parameters(), lr=LR, weight_decay=1e-3)
    scheduler = torch.optim.lr_scheduler.ReduceLROnPlateau(
        optimizer, mode="min", factor=0.5, patience=5
    )
    criterion = nn.SmoothL1Loss()
    best_val = float("inf")
    best_state = None
    history = []
    patience, stale = 10, 0

    for epoch in range(1, EPOCHS + 1):
        model.train()
        train_losses = []
        # Keep each video as a sequence; temporal model sees neighboring seconds.
        rng.shuffle(train_samples)
        for sample in train_samples:
            x = torch.tensor(sample["X"], dtype=torch.float32)
            y = torch.tensor(sample["y"], dtype=torch.float32)
            optimizer.zero_grad()
            pred = model(x)
            loss = criterion(pred, y)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=1.0)
            optimizer.step()
            train_losses.append(float(loss.item()))

        val_metrics = _evaluate(model, val_samples)
        val_loss = val_metrics["mse"]
        scheduler.step(val_loss)
        train_loss = float(np.mean(train_losses)) if train_losses else 0.0
        history.append({"epoch": epoch, "train_loss": train_loss, "val_mse": val_loss})
        print(
            f"Epoch {epoch:02d}/{EPOCHS} | train_loss={train_loss:.5f} "
            f"| val_mse={val_loss:.5f} | val_r={val_metrics['pearson_r']:.4f} "
            f"| map15={val_metrics['map15']:.4f}"
        )

        if val_loss < best_val:
            best_val = val_loss
            best_state = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
            stale = 0
        else:
            stale += 1
        if stale >= patience:
            print(f"Early stopping at epoch {epoch}.")
            break

    if best_state is None:
        raise RuntimeError("Training did not produce a valid checkpoint.")
    model.load_state_dict(best_state)
    final_metrics = _evaluate(model, val_samples)

    MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    torch.save({
        "model_state_dict": model.state_dict(),
        "feature_names": FEATURE_NAMES,
        "model_type": "TCN",
        "feature_version": FEATURE_VERSION,
        "dataset": "MR.HiSum local videos",
        "train_video_count": len(train_samples),
        "val_video_count": len(val_samples),
    }, MODEL_PATH)

    report = {
        "model_name": "MRHiSumTemporalHighlightNet",
        "model_type": "TCN",
        "dataset": "MR.HiSum local videos",
        "total_videos_trained": len(samples),
        "train_video_count": len(train_samples),
        "val_video_count": len(val_samples),
        "feature_version": FEATURE_VERSION,
        "feature_names": FEATURE_NAMES,
        "metrics": {
            "best_val_mse": round(final_metrics["mse"], 6),
            "val_mae": round(final_metrics["mae"], 6),
            "val_pearson_r": round(final_metrics["pearson_r"], 6),
            "val_map50": round(final_metrics["map50"], 6),
            "val_map15": round(final_metrics["map15"], 6),
        },
        "training_time_sec": round(time.perf_counter() - started, 2),
        "epoch_history": history,
        "videos": [{"video_id": s["video_id"], "youtube_id": s["youtube_id"],
                    "frames": len(s["y"])} for s in samples],
    }
    REPORT_PATH.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("TRAINING_COMPLETE:", json.dumps(report["metrics"], indent=2))


if __name__ == "__main__":
    train()
