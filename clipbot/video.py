"""Montage 9:16 avec FFmpeg : fond flouté + gameplay centré.

Rendu (1080x1920) :
  - fond : le clip agrandi pour remplir l'écran, flou gaussien (gblur) et assombri.
    Le flou est calculé en 270x480 puis agrandi : même rendu, ~16x moins de calcul.
  - premier plan : le gameplay sur toute la largeur (1080 px), ratio d'origine
    conservé (1080x608 pour du 16:9, 1080x675 pour du 16:10), centré verticalement.
  - H.264 (yuv420p, faststart) + AAC 48 kHz, 60 fps si la source est en 60 fps.

FFmpeg tourne en priorité « inactive » et est tué si Valorant démarre.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from .guard import GameRunning
from .logs import get_logger

OUT_W, OUT_H = 1080, 1920
IDLE_PRIORITY = getattr(subprocess, "IDLE_PRIORITY_CLASS", 0)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class RenderError(Exception):
    pass


@dataclass
class MediaInfo:
    width: int
    height: int
    fps: float
    duration: float
    audio_streams: int


def find_ffmpeg(configured: str = "") -> str:
    if configured:
        return configured
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:  # pragma: no cover
        raise RenderError("FFmpeg introuvable : installe-le (winget install Gyan.FFmpeg) "
                          "ou `pip install imageio-ffmpeg`.") from exc


def probe(ffmpeg: str, path: Path) -> MediaInfo:
    """Lit résolution, fps, durée et nombre de pistes audio (sortie de `ffmpeg -i`)."""
    proc = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    text = proc.stderr
    video = re.search(r"Stream #\S+.*?Video: .*", text)
    if not video:
        raise RenderError(f"aucune piste vidéo dans {path.name}")
    line = video.group(0)
    size = re.search(r"(\d{2,5})x(\d{2,5})", line)
    fps = re.search(r"([\d.]+) fps", line) or re.search(r"([\d.]+) tbr", line)
    dur = re.search(r"Duration: (\d+):(\d+):([\d.]+)", text)
    duration = (int(dur.group(1)) * 3600 + int(dur.group(2)) * 60 + float(dur.group(3))) if dur else 0.0
    rotation = re.search(r"rotation of (-?[\d.]+)", text)
    w, h = int(size.group(1)), int(size.group(2))
    if rotation and abs(float(rotation.group(1))) % 180 == 90:
        w, h = h, w
    return MediaInfo(width=w, height=h, fps=float(fps.group(1)) if fps else 30.0,
                     duration=duration, audio_streams=len(re.findall(r"Stream #\S+.*?Audio:", text)))


def target_fps(src_fps: float, max_fps: int = 60) -> str:
    """60 fps si la source est en ~60 fps, sinon la cadence d'origine (plafonnée)."""
    if src_fps >= 47:
        return str(min(60, max_fps))
    if src_fps >= 28:
        return str(min(30, max_fps))
    return str(Fraction(src_fps).limit_denominator(1001)) if src_fps > 0 else "30"


def foreground_size(w: int, h: int) -> tuple[int, int]:
    """Largeur 1080, hauteur selon le ratio source (paire), plafonnée à l'écran."""
    fh = round(OUT_W * h / w / 2) * 2
    if fh <= OUT_H:
        return OUT_W, fh
    return round(OUT_H * w / h / 2) * 2, OUT_H


def build_filter(info: MediaInfo, cfg) -> str:
    fw, fh = foreground_size(info.width, info.height)
    sigma = float(cfg["background_blur_sigma"])
    bright = float(cfg["background_brightness"])
    fps = target_fps(info.fps, int(cfg["video_max_fps"]))
    return (
        "[0:v]setsar=1,split=2[bgsrc][fgsrc];"
        f"[bgsrc]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
        f"gblur=sigma={sigma:g},scale={OUT_W}:{OUT_H}:flags=bicubic,eq=brightness={bright:g}[bg];"
        f"[fgsrc]scale={fw}:{fh}:flags=lanczos[fg];"
        f"[bg][fg]overlay=(W-w)/2:(H-h)/2,fps={fps},format=yuv420p[v]"
    )


def render(src: Path, dest: Path, cfg, guard, audio_track: int = 0) -> Path:
    """Encode `src` en 9:16 dans `dest`. Lève GameRunning si Valorant démarre."""
    log = get_logger()
    ffmpeg = find_ffmpeg(cfg["ffmpeg_path"])
    info = probe(ffmpeg, src)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.stem + ".part.mp4")
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
        "-filter_complex", build_filter(info, cfg), "-map", "[v]",
    ]
    if info.audio_streams:
        cmd += ["-map", f"0:a:{min(audio_track, info.audio_streams - 1)}",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]
    cmd += [
        "-c:v", "libx264", "-preset", str(cfg["video_preset"]), "-crf", str(cfg["video_crf"]),
        "-profile:v", "high", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        "-threads", str(int(cfg["ffmpeg_threads"])), str(tmp),
    ]
    log.info("Montage 9:16 (%dx%d @ %.2f fps, %.1f s) -> %s", info.width, info.height, info.fps,
             info.duration, dest.name)
    started = time.monotonic()
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                            creationflags=IDLE_PRIORITY | NO_WINDOW)
    try:
        while proc.poll() is None:
            guard.check()
            time.sleep(1)
    except GameRunning:
        proc.kill()
        proc.wait()
        tmp.unlink(missing_ok=True)
        raise
    except BaseException:
        proc.kill()
        proc.wait()
        tmp.unlink(missing_ok=True)
        raise
    err = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
    if proc.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise RenderError(f"FFmpeg a échoué ({proc.returncode}) : {err.strip()[-800:]}")
    tmp.replace(dest)
    log.info("Montage terminé en %.0f s (%.1f Mo).", time.monotonic() - started,
             dest.stat().st_size / 1e6)
    return dest
