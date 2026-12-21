"""Montage 9:16 avec FFmpeg.

Deux mises en page (config "video_layout") :
  - "fill" (défaut) : plein écran pour téléphone. Le clip est agrandi pour couvrir
    tout le 1080x1920 et recadré au centre (là où se trouve le viseur).
  - "blur" : clip entier au centre sur un fond flouté :
Rendu "blur" (1080x1920) :
  - fond : le clip agrandi pour remplir l'écran, flou gaussien (gblur) et assombri.
    Le flou est calculé en 270x480 puis agrandi : même rendu, ~16x moins de calcul.
  - premier plan : le gameplay sur toute la largeur (1080 px), ratio d'origine
    conservé (1080x608 pour du 16:9, 1080x675 pour du 16:10), centré verticalement.
  - H.264 (yuv420p, faststart) + AAC 48 kHz, 60 fps si la source est en 60 fps.
  - plusieurs clips courts peuvent être enchaînés dans une seule vidéo (concat).

FFmpeg tourne en priorité « inactive » et est tué si Valorant démarre.
"""

from __future__ import annotations

import math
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


def mean_volume(ffmpeg: str, path: Path, stream: str = "0:a:0") -> float | None:
    """Volume moyen (dB) d'une piste audio, via le filtre volumedetect."""
    proc = subprocess.run([ffmpeg, "-hide_banner", "-nostats", "-i", str(path), "-map", stream,
                           "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", creationflags=IDLE_PRIORITY | NO_WINDOW)
    m = re.search(r"mean_volume: (-?[\d.]+) dB", proc.stderr)
    return float(m.group(1)) if m else None


def music_gain(ffmpeg: str, sources: list[tuple[Path, "MediaInfo"]], music: Path, cfg,
               audio_track: int = 0) -> float:
    """Gain à appliquer à la musique pour qu'elle soit `music_db_below_game` dB sous le jeu."""
    power, weight = 0.0, 0.0
    for path, info in sources:
        if not info.audio_streams:
            continue
        db = mean_volume(ffmpeg, path, f"0:a:{min(audio_track, info.audio_streams - 1)}")
        if db is not None and db > -90:
            power += info.duration * 10 ** (db / 10)
            weight += info.duration
    game_db = 10 * math.log10(power / weight) if weight else -40.0
    music_db = mean_volume(ffmpeg, music) or -20.0
    target = game_db - float(cfg["music_db_below_game"])
    return min(1.0, 10 ** ((target - music_db) / 20))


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


def build_filter(infos: list[MediaInfo], cfg, audio_track: int = 0, music: bool = False,
                 music_gain_value: float = 0.05) -> str:
    """Graphe FFmpeg : chaque entrée est mise en 9:16, puis toutes sont enchaînées (concat).

    Toutes les entrées passent à la même cadence (60 fps si l'une d'elles est en ~60 fps)
    et au même format audio (48 kHz stéréo). Un clip sans son reçoit un silence de sa
    durée, et la piste audio de chaque clip est calée sur la durée de sa vidéo pour que
    le son reste synchronisé d'un clip à l'autre.
    """
    sigma = float(cfg["background_blur_sigma"])
    bright = float(cfg["background_brightness"])
    fps = target_fps(max(i.fps for i in infos), int(cfg["video_max_fps"]))
    fill = str(cfg["video_layout"]).lower() != "blur"
    parts, labels = [], []
    for n, info in enumerate(infos):
        fw, fh = foreground_size(info.width, info.height)
        if fill:
            parts.append(
                f"[{n}:v:0]setsar=1,scale={OUT_W}:{OUT_H}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={OUT_W}:{OUT_H},fps={fps},format=yuv420p,setsar=1,setpts=PTS-STARTPTS[v{n}]"
            )
        else:
            parts.append(
                f"[{n}:v:0]setsar=1,split=2[bgsrc{n}][fgsrc{n}];"
                f"[bgsrc{n}]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
                f"gblur=sigma={sigma:g},scale={OUT_W}:{OUT_H}:flags=bicubic,eq=brightness={bright:g}[bg{n}];"
                f"[fgsrc{n}]scale={fw}:{fh}:flags=lanczos[fg{n}];"
                f"[bg{n}][fg{n}]overlay=(W-w)/2:(H-h)/2,fps={fps},format=yuv420p,setsar=1,setpts=PTS-STARTPTS[v{n}]"
            )
        if info.audio_streams:
            track = min(audio_track, info.audio_streams - 1)
            parts.append(
                f"[{n}:a:{track}]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"asetpts=PTS-STARTPTS,apad,atrim=0:{info.duration:.3f}[a{n}]"
            )
        else:
            parts.append(f"anullsrc=r=48000:cl=stereo,atrim=0:{info.duration:.3f},"
                         f"aformat=sample_fmts=fltp:channel_layouts=stereo[a{n}]")
        labels.append(f"[v{n}][a{n}]")
    if not music:
        parts.append(f"{''.join(labels)}concat=n={len(infos)}:v=1:a=1[v][a]")
        return ";".join(parts)
    # Musique de fond (dernière entrée, bouclée) : très bas volume, fondus d'entrée et de
    # sortie, mixée sous le son du jeu sans le baisser (normalize=0).
    total = sum(i.duration for i in infos)
    vol = music_gain_value
    fade_out = max(0.0, total - 2.0)
    parts.append(f"{''.join(labels)}concat=n={len(infos)}:v=1:a=1[v][game]")
    parts.append(
        f"[{len(infos)}:a:0]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
        f"atrim=0:{total:.3f},asetpts=PTS-STARTPTS,volume={vol:g},"
        f"afade=t=in:d=1.5,afade=t=out:st={fade_out:.3f}:d=2[bgm]"
    )
    parts.append("[game][bgm]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]")
    return ";".join(parts)


def render(sources: list[tuple[Path, MediaInfo]], dest: Path, cfg, guard, audio_track: int = 0,
           music: Path | None = None) -> Path:
    """Encode un ou plusieurs clips (bout à bout, dans l'ordre) en 9:16 dans `dest`.

    Lève GameRunning si Valorant démarre pendant l'encodage.
    """
    log = get_logger()
    ffmpeg = find_ffmpeg(cfg["ffmpeg_path"])
    infos = [info for _, info in sources]
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.stem + ".part.mp4")
    threads = int(cfg["ffmpeg_threads"])
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    if threads > 0:   # limite aussi les filtres (flou, mise à l'échelle), pas seulement x264
        cmd += ["-filter_complex_threads", str(threads)]
    for path, _ in sources:
        cmd += ["-i", str(path)]
    gain = 0.0
    if music is not None:
        gain = music_gain(ffmpeg, sources, music, cfg, audio_track)
        cmd += ["-stream_loop", "-1", "-i", str(music)]
        log.info("Musique de fond : %s (%g dB sous le son du jeu, gain %.4f)", music.name,
                 float(cfg["music_db_below_game"]), gain)
    cmd += [
        "-filter_complex", build_filter(infos, cfg, audio_track, music=music is not None,
                                        music_gain_value=gain),
        "-map", "[v]", "-map", "[a]",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-c:v", "libx264", "-preset", str(cfg["video_preset"]), "-crf", str(cfg["video_crf"]),
        "-profile:v", "high", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        "-threads", str(threads), str(tmp),
    ]
    for path, info in sources:
        log.info("Montage 9:16 : %s (%dx%d @ %.2f fps, %.1f s)", path.name, info.width, info.height,
                 info.fps, info.duration)
    log.info("Rendu de %d clip(s), %.1f s au total -> %s", len(sources),
             sum(i.duration for i in infos), dest.name)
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
        raise RenderError(f"FFmpeg a échoué ({proc.returncode}) : {err.strip()[:800]}")
    tmp.replace(dest)
    log.info("Montage terminé en %.0f s (%.1f Mo).", time.monotonic() - started,
             dest.stat().st_size / 1e6)
    return dest
