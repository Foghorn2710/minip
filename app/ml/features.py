"""Aligned 1-second multimodal features for Clippng training and inference.

Feature order is intentionally unchanged (10 columns) so the inference pipeline
can keep using FEATURE_NAMES from app.ml.model.
"""
from __future__ import annotations

import re
from typing import Iterable

import cv2
import librosa
import numpy as np

from app.config import HOOK_KEYWORDS

SAMPLE_RATE = 16_000
FEATURE_VERSION = "aligned_1s_v2"


def _safe_norm(arr: np.ndarray) -> np.ndarray:
    """Per-video min-max normalization with a stable all-constant fallback."""
    arr = np.asarray(arr, dtype=np.float32)
    if arr.size == 0:
        return arr
    lo = float(np.nanmin(arr))
    hi = float(np.nanmax(arr))
    if not np.isfinite(lo) or not np.isfinite(hi) or hi - lo < 1e-8:
        return np.zeros_like(arr, dtype=np.float32)
    return np.clip((arr - lo) / (hi - lo), 0.0, 1.0).astype(np.float32)


def _audio_features_per_second(audio_path: str) -> tuple[np.ndarray, dict]:
    """Compute every acoustic feature from the same [t, t+1) audio interval."""
    y, sr = librosa.load(audio_path, sr=SAMPLE_RATE, mono=True)
    if y.size == 0:
        raise ValueError(f"Audio is empty: {audio_path}")

    n_sec = max(1, int(np.ceil(len(y) / sr)))
    rms = np.zeros(n_sec, dtype=np.float32)
    onset = np.zeros(n_sec, dtype=np.float32)
    centroid = np.zeros(n_sec, dtype=np.float32)
    zcr = np.zeros(n_sec, dtype=np.float32)

    # Same exact one-second bins for all four features. Pad only the final bin.
    for t in range(n_sec):
        chunk = y[t * sr:(t + 1) * sr]
        if chunk.size == 0:
            continue
        if chunk.size < sr:
            chunk = np.pad(chunk, (0, sr - chunk.size))
        rms[t] = float(np.sqrt(np.mean(np.square(chunk, dtype=np.float64))))

        # Short-time descriptors within the same one-second interval.
        cent = librosa.feature.spectral_centroid(
            y=chunk, sr=sr, n_fft=2048, hop_length=512
        )
        centroid[t] = float(np.mean(cent)) if cent.size else 0.0

        z = librosa.feature.zero_crossing_rate(
            chunk, frame_length=2048, hop_length=512
        )
        zcr[t] = float(np.mean(z)) if z.size else 0.0

        onset_env = librosa.onset.onset_strength(
            y=chunk, sr=sr, hop_length=512, n_fft=2048
        )
        onset[t] = float(np.mean(onset_env)) if onset_env.size else 0.0

    raw = {
        "rms": rms,
        "onset": onset,
        "centroid": centroid,
        "zcr": zcr,
    }
    return np.stack([rms, onset, centroid, zcr], axis=1), {
        "sample_rate": sr,
        "audio_duration": float(len(y) / sr),
        "n_audio_seconds": n_sec,
        "raw": raw,
    }


def extract_visual_1fps_features(video_path: str, n_seconds: int) -> tuple[np.ndarray, np.ndarray]:
    """Read one frame at each integer-second timestamp."""
    motion = np.zeros(n_seconds, dtype=np.float32)
    face_pres = np.zeros(n_seconds, dtype=np.float32)

    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise RuntimeError(f"Could not open video: {video_path}")

    fps = float(cap.get(cv2.CAP_PROP_FPS))
    if not np.isfinite(fps) or fps <= 0:
        cap.release()
        raise RuntimeError(f"Invalid FPS for video: {video_path}")

    cascade = cv2.CascadeClassifier(
        cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
    )
    prev_gray = None
    for sec in range(n_seconds):
        cap.set(cv2.CAP_PROP_POS_MSEC, sec * 1000.0)
        ret, frame = cap.read()
        if not ret:
            break
        small = cv2.resize(frame, (160, 90))
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        if prev_gray is not None:
            motion[sec] = float(
                np.mean(cv2.absdiff(gray, prev_gray), dtype=np.float64)
            )
        prev_gray = gray
        faces = cascade.detectMultiScale(
            gray, scaleFactor=1.2, minNeighbors=4, minSize=(18, 18)
        )
        face_pres[sec] = 1.0 if len(faces) else 0.0

    cap.release()
    return _safe_norm(motion), face_pres


def _speech_features(
    n_seconds: int,
    whisper_segments: list[dict],
    custom_keywords: set[str] | None,
) -> tuple[np.ndarray, np.ndarray]:
    active_keywords = {str(k).lower() for k in (HOOK_KEYWORDS | (custom_keywords or set()))}
    speech_density = np.zeros(n_seconds, dtype=np.float32)
    hook_density = np.zeros(n_seconds, dtype=np.float32)

    # Pre-normalize segment data once; avoid rescanning every segment for every second.
    parsed = []
    for seg in whisper_segments:
        start = max(0.0, float(seg.get("start", 0.0)))
        end = max(start, float(seg.get("end", start)))
        text = str(seg.get("text", "")).lower()
        parsed.append((start, end, text))

    for t in range(n_seconds):
        lo, hi = float(t), float(t + 1)
        overlap = sum(max(0.0, min(hi, end) - max(lo, start))
                      for start, end, _ in parsed)
        speech_density[t] = min(1.0, overlap)

        # Keep the existing contextual window definition for feature compatibility.
        context_text = " ".join(
            text for start, end, text in parsed
            if end >= max(0.0, t - 2.0) and start <= t + 5.0
        )
        words = set(re.findall(r"[a-z0-9]+", context_text))
        hook_density[t] = min(1.0, len(words.intersection(active_keywords)) * 0.25)

    return speech_density, hook_density


def extract_multimodal_features(
    video_path: str,
    audio_path: str,
    whisper_segments: list[dict],
    custom_keywords: set[str] | None = None,
) -> tuple[np.ndarray, dict]:
    """Return a (T, 10) feature matrix with all features on integer-second bins."""
    _, audio_meta = _audio_features_per_second(audio_path)
    n_audio = int(audio_meta["n_audio_seconds"])
    motion_norm, face_pres = extract_visual_1fps_features(video_path, n_audio)
    speech_density, hook_density = _speech_features(
        n_audio, whisper_segments, custom_keywords
    )

    raw = audio_meta["raw"]
    rms_norm = _safe_norm(raw["rms"])
    onset_norm = _safe_norm(raw["onset"])
    centroid_norm = _safe_norm(raw["centroid"])
    zcr_norm = _safe_norm(raw["zcr"])

    rms_delta = np.zeros(n_audio, dtype=np.float32)
    if n_audio > 1:
        rms_delta[1:] = np.abs(np.diff(rms_norm))
    rms_delta = _safe_norm(rms_delta)

    local_contrast = np.zeros(n_audio, dtype=np.float32)
    for t in range(n_audio):
        lo, hi = max(0, t - 7), min(n_audio, t + 8)
        local_contrast[t] = max(
            0.0, float(rms_norm[t] - np.mean(rms_norm[lo:hi]))
        )
    local_contrast = _safe_norm(local_contrast)

    features = np.stack(
        [
            rms_norm, rms_delta, local_contrast, onset_norm, centroid_norm,
            zcr_norm, motion_norm, face_pres, speech_density, hook_density,
        ],
        axis=1,
    ).astype(np.float32)

    meta = {
        "feature_version": FEATURE_VERSION,
        "total_duration": audio_meta["audio_duration"],
        "n_sec": int(features.shape[0]),
        "rms_norm": rms_norm,
    }
    return features, meta
