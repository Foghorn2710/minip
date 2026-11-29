"""FFmpeg-only clip formats: blurred-background vertical and original shape.

The face-tracking vertical crop stays in video_processor.reframe_vertical_opencv.
"""

import os
import subprocess
import time

CLIP_FORMATS = ("crop", "blur", "original")


def normalize_format(value: str | None) -> str:
    value = (value or "crop").strip().lower()
    return value if value in CLIP_FORMATS else "crop"


def cut_clip_ffmpeg(
    video_path: str,
    start_sec: float,
    end_sec: float,
    output_path: str,
    mode: str,
    stats_out: dict | None = None,
) -> None:
    """Cut [start_sec, end_sec] into output_path.

    mode "blur":     1080x1920-style vertical (720x1280) with the whole frame centred over a blurred copy of itself.
    mode "original": the same shape as the source video, just trimmed.
    """
    t0 = time.perf_counter()
    duration = max(0.5, end_sec - start_sec)
    cmd = ["ffmpeg", "-y", "-ss", str(start_sec), "-t", str(duration), "-i", video_path]
    if mode == "blur":
        graph = (
            "[0:v]split=2[a][b];"
            "[a]scale=720:1280:force_original_aspect_ratio=increase,crop=720:1280,boxblur=28:6[bg];"
            "[b]scale=720:1280:force_original_aspect_ratio=decrease[fg];"
            "[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1,format=yuv420p[v]"
        )
        cmd += ["-filter_complex", graph, "-map", "[v]"]
    else:
        # even width/height are required by H.264
        cmd += ["-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2,setsar=1,format=yuv420p", "-map", "0:v:0"]
    cmd += [
        "-map", "0:a:0?",
        "-c:v", "libx264", "-preset", "fast", "-crf", "23",
        "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart",
        output_path,
    ]
    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    if stats_out is not None:
        stats_out.update({
            "clip": os.path.basename(output_path),
            "frames_processed": 0,
            "detections_run": 0,
            "faces_found": 0,
            "hit_rate_pct": 0.0,
            "opencv_sec": 0.0,
            "ffmpeg_mux_sec": round(time.perf_counter() - t0, 3),
        })
