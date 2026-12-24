"""Montage 9:16 avec FFmpeg.

Deux mises en page (config "video_layout") :
  - "fill" (défaut) : plein écran pour téléphone. Le clip est agrandi pour couvrir
    tout le 1080x1920 et recadré au centre (là où se trouve le viseur). Le kill feed
    (en haut à droite du jeu, hors du cadre après recadrage) est recopié en haut à
    droite de la vidéo, bords adoucis.
  - "blur" : clip entier au centre sur un fond flouté (le flou est calculé en 270x480
    puis agrandi : même rendu, ~16x moins de calcul).

Autres traitements :
  - plusieurs clips courts peuvent être enchaînés dans une seule vidéo (concat) ;
  - accroche : le titre Medal du clip incrusté pendant les 3 premières secondes ;
  - musique libre de droits mixée très bas sous le son du jeu ;
  - H.264 (yuv420p, faststart) + AAC 48 kHz, 60 fps si la source est en 60 fps.

FFmpeg tourne en priorité « inactive » et peut être interrompu si Valorant démarre.
"""

from __future__ import annotations

import math
import re
import shutil
import subprocess
import time
from array import array
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from .logs import get_logger

OUT_W, OUT_H = 1080, 1920
IDLE_PRIORITY = getattr(subprocess, "IDLE_PRIORITY_CLASS", 0)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Kill feed de Valorant, en fractions de la HAUTEUR de l'image source (l'interface
# du jeu suit la hauteur) : ancré en haut à droite, sous le bandeau des scores.
KF_LEFT, KF_RIGHT = 0.46, 0.004      # distance au bord droit (début, fin)
KF_TOP, KF_BOTTOM = 0.12, 0.28
KF_OUT_W = 600                       # largeur dans la vidéo 1080x1920
KF_OUT_X, KF_OUT_Y = OUT_W - KF_OUT_W - 18, 250
KF_FEATHER = 14                      # bords adoucis (px)

# Accroche (titre) : police Windows, 3 premières secondes.
HOOK_FONTS = ("seguibl.ttf", "segoeuib.ttf", "arialbd.ttf", "impact.ttf")
HOOK_SECONDS = 3.0
HOOK_FADE = 0.4
HOOK_FONT_SIZE = 66
HOOK_LINE_CHARS = 24
HOOK_MAX_LINES = 3
HOOK_Y = 580                          # sous le kill feed, au-dessus du viseur
HOOK_LINE_SPACING = 96


class RenderError(Exception):
    pass


@dataclass
class MediaInfo:
    width: int
    height: int
    fps: float
    duration: float
    audio_streams: int


@dataclass
class Source:
    """Un clip à monter : fichier, infos, et extrait gardé (début, durée)."""
    path: Path
    info: MediaInfo
    start: float = 0.0
    duration: float | None = None

    @property
    def length(self) -> float:
        if self.duration is not None:
            return self.duration
        return max(0.0, self.info.duration - self.start)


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
    if not size:
        raise RenderError(f"résolution illisible dans {path.name}")
    fps = re.search(r"([\d.]+) fps", line) or re.search(r"([\d.]+) tbr", line)
    dur = re.search(r"Duration: (\d+):(\d+):([\d.]+)", text)
    duration = (int(dur.group(1)) * 3600 + int(dur.group(2)) * 60 + float(dur.group(3))) if dur else 0.0
    rotation = re.search(r"rotation of (-?[\d.]+)", text)
    w, h = int(size.group(1)), int(size.group(2))
    if rotation and abs(float(rotation.group(1))) % 180 == 90:
        w, h = h, w
    return MediaInfo(width=w, height=h, fps=float(fps.group(1)) if fps else 30.0,
                     duration=duration, audio_streams=len(re.findall(r"Stream #\S+.*?Audio:", text)))


def _seek_args(start: float, duration: float | None) -> list[str]:
    args = []
    if start > 0:
        args += ["-ss", f"{start:.3f}"]
    if duration is not None:
        args += ["-t", f"{duration:.3f}"]
    return args


def volume_stats(ffmpeg: str, path: Path, stream: str = "0:a:0", start: float = 0.0,
                 duration: float | None = None) -> tuple[float, float] | None:
    """(volume moyen, crête) en dB d'une piste audio, via le filtre volumedetect."""
    proc = subprocess.run([ffmpeg, "-hide_banner", "-nostats", *_seek_args(start, duration), "-i", str(path),
                           "-map", stream, "-af", "volumedetect", "-f", "null", "-"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          creationflags=IDLE_PRIORITY | NO_WINDOW)
    mean = re.search(r"mean_volume: (-?[\d.]+) dB", proc.stderr)
    peak = re.search(r"max_volume: (-?[\d.]+) dB", proc.stderr)
    if not mean:
        return None
    return float(mean.group(1)), float(peak.group(1)) if peak else 0.0


def mean_volume(ffmpeg: str, path: Path, stream: str = "0:a:0", start: float = 0.0,
                duration: float | None = None) -> float | None:
    """Volume moyen (dB) d'une piste audio."""
    stats = volume_stats(ffmpeg, path, stream, start, duration)
    return stats[0] if stats else None


GAME_PEAK_CEILING_DB = -1.5    # crête maximale du son du jeu après remontée (pas de saturation)
GAME_MAX_BOOST_DB = 30.0


def plan_gains(levels: list[tuple[float, float, float]], music_db: float | None, cfg) -> tuple[float, float]:
    """Gains (jeu, musique) à partir de (durée, moyenne dB, crête dB) de chaque source.

    Medal enregistre souvent le jeu très bas (≈ -44 dB de moyenne, -41 LUFS) : le son du jeu
    est remonté vers `game_audio_target_db` sans que sa crête dépasse -1,5 dBFS, puis la
    musique est calée `music_db_below_game` dB sous ce son remonté.
    """
    power = sum(d * 10 ** (m / 10) for d, m, _ in levels)
    weight = sum(d for d, _, _ in levels)
    game_db = 10 * math.log10(power / weight) if weight and power > 0 else -40.0
    peak = max((pk for _, _, pk in levels), default=-40.0)
    target = float(cfg["game_audio_target_db"])
    boost = 0.0
    if target < 0 and levels:
        boost = min(target - game_db, GAME_PEAK_CEILING_DB - peak, GAME_MAX_BOOST_DB)
        boost = max(0.0, boost)          # jamais baisser un jeu déjà fort
    game_gain = 10 ** (boost / 20)
    if music_db is None:
        return game_gain, 0.0
    music_target = game_db + boost - float(cfg["music_db_below_game"])
    return game_gain, min(1.0, 10 ** ((music_target - music_db) / 20))


def audio_gains(ffmpeg: str, sources: list[Source], music: Path | None, cfg,
                audio_track: int = 0) -> tuple[float, float]:
    """Mesure le jeu (extraits utilisés) et la musique, puis renvoie (gain du jeu, gain de la musique)."""
    levels = []
    for src in sources:
        if not src.info.audio_streams:
            continue
        stats = volume_stats(ffmpeg, src.path, f"0:a:{min(audio_track, src.info.audio_streams - 1)}",
                             src.start, src.duration)
        if stats and stats[0] > -90:
            levels.append((src.length, stats[0], stats[1]))
    music_db = (mean_volume(ffmpeg, music) or -20.0) if music is not None else None
    return plan_gains(levels, music_db, cfg)


# --- découpe des vidéos longues -------------------------------------------------
def best_window(energies: list[float], window_blocks: int, tolerance: float = 0.97) -> int:
    """Indice du bloc de départ de la fenêtre la plus « active ».

    L'activité d'un bloc est son énergie au-dessus du niveau médian (les tirs et les
    kills ressortent, le bruit de fond constant ne compte pas). À activité presque
    égale, la fenêtre la plus tardive l'emporte : un clip Medal se termine sur l'action.
    """
    n = len(energies)
    if window_blocks >= n:
        return 0
    med = sorted(energies)[n // 2]
    act = [max(0.0, e - med) for e in energies]
    prefix = [0.0]
    for a in act:
        prefix.append(prefix[-1] + a)
    scores = [prefix[i + window_blocks] - prefix[i] for i in range(n - window_blocks + 1)]
    best = max(scores)
    if best <= 0:
        return n - window_blocks           # aucun pic : on garde la fin
    return max(i for i, s in enumerate(scores) if s >= best * tolerance)


def action_start(ffmpeg: str, path: Path, total: float, window: float, audio_stream: int = 0) -> float:
    """Début (s) de l'extrait de `window` secondes le plus intense d'une vidéo de `total` secondes."""
    if total <= window:
        return 0.0
    rate, block = 4000, 1000            # blocs de 0,25 s
    proc = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(path),
                           "-map", f"0:a:{audio_stream}", "-ac", "1", "-ar", str(rate), "-f", "s16le", "-"],
                          capture_output=True, creationflags=IDLE_PRIORITY | NO_WINDOW)
    raw = proc.stdout[: len(proc.stdout) // 2 * 2]
    samples = array("h")
    samples.frombytes(raw)
    if proc.returncode != 0 or len(samples) < block * 4:
        return round(total - window, 3)  # pas de son exploitable : la fin du clip
    energies = []
    for i in range(0, len(samples) - block + 1, block):
        chunk = samples[i:i + block]
        energies.append(sum(x * x for x in chunk) / block)
    window_blocks = max(1, int(window * rate / block))
    start = best_window(energies, window_blocks) * block / rate
    return round(min(max(0.0, start), total - window), 3)


def plan_trim(durations: list[float], max_total: float, min_keep: float = 5.0) -> tuple[int, float] | None:
    """Si la vidéo dépasse `max_total`, renvoie (indice du clip le plus long, durée à garder)."""
    total = sum(durations)
    if max_total <= 0 or total <= max_total or not durations:
        return None
    i = max(range(len(durations)), key=lambda k: durations[k])
    keep = max(min_keep, durations[i] - (total - max_total))
    if keep >= durations[i]:
        return None
    return i, round(keep, 3)


# --- graphe de filtres -------------------------------------------------------------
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


def _even(v: float) -> int:
    return max(2, int(round(v / 2)) * 2)


def killfeed_box(w: int, h: int) -> tuple[int, int, int, int] | None:
    """Zone du kill feed dans l'image source (x, y, largeur, hauteur), paire."""
    if w < h:   # vidéo déjà verticale : pas de kill feed à recopier
        return None
    x = _even(w - KF_LEFT * h)
    cw = _even((KF_LEFT - KF_RIGHT) * h)
    y = _even(KF_TOP * h)
    ch = _even((KF_BOTTOM - KF_TOP) * h)
    if x + cw > w:
        cw = _even(w - x - 1)
    return x, y, cw, ch


def wrap_hook(text: str, width: int = HOOK_LINE_CHARS, max_lines: int = HOOK_MAX_LINES) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for word in words:
        if len(word) > width:
            word = word[:width - 1] + "…"
        if cur and len(cur) + 1 + len(word) > width:
            lines.append(cur)
            cur = word
        else:
            cur = f"{cur} {word}".strip()
    if cur:
        lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1][:width - 1].rstrip() + "…"
    return lines


def build_filter(sources: list[Source], cfg, audio_track: int = 0, music: bool = False,
                 music_gain_value: float = 0.05, hook_files: list[str] | None = None,
                 game_gain_value: float = 1.0,
                 hook_font: str | None = None) -> str:
    """Graphe FFmpeg : chaque entrée est mise en 9:16, puis toutes sont enchaînées (concat).

    Toutes les entrées passent à la même cadence (60 fps si l'une d'elles est en ~60 fps)
    et au même format audio (48 kHz stéréo). Un clip sans son reçoit un silence de sa
    durée, et la piste audio de chaque clip est calée sur la durée de sa vidéo pour que
    le son reste synchronisé d'un clip à l'autre.
    """
    sigma = float(cfg["background_blur_sigma"])
    bright = float(cfg["background_brightness"])
    fps = target_fps(max(s.info.fps for s in sources), int(cfg["video_max_fps"]))
    fill = str(cfg["video_layout"]).lower() != "blur"
    killfeed = fill and bool(cfg["killfeed_overlay"])
    parts, labels = [], []
    for n, src in enumerate(sources):
        info, length = src.info, src.length
        fw, fh = foreground_size(info.width, info.height)
        box = killfeed_box(info.width, info.height) if killfeed else None
        if fill and box:
            x, y, cw, ch = box
            kh = _even(KF_OUT_W * ch / cw)
            f = KF_FEATHER
            parts.append(
                f"[{n}:v:0]setsar=1,split=2[main{n}][kfsrc{n}];"
                f"[main{n}]scale={OUT_W}:{OUT_H}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={OUT_W}:{OUT_H}[bg{n}];"
                f"[kfsrc{n}]crop={cw}:{ch}:{x}:{y},scale={KF_OUT_W}:{kh}:flags=lanczos,format=yuva420p[kfc{n}];"
                f"color=c=black:s={KF_OUT_W}x{kh}:r={fps}:d={length + 1:.3f},format=yuv420p,"
                f"drawbox=x={f}:y={f}:w={KF_OUT_W - 2 * f}:h={kh - 2 * f}:color=white:t=fill,"
                f"gblur=sigma={f / 2:g}[kfm{n}];"
                f"[kfc{n}][kfm{n}]alphamerge[kf{n}];"
                f"[bg{n}][kf{n}]overlay=x={KF_OUT_X}:y={KF_OUT_Y}:shortest=1,"
                f"fps={fps},format=yuv420p,setsar=1,setpts=PTS-STARTPTS[v{n}]"
            )
        elif fill:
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
                f"asetpts=PTS-STARTPTS,apad,atrim=0:{length:.3f}"
                + (f",volume={game_gain_value:.4f}" if abs(game_gain_value - 1.0) > 1e-4 else "") + f"[a{n}]"
            )
        else:
            parts.append(f"anullsrc=r=48000:cl=stereo,atrim=0:{length:.3f},"
                         f"aformat=sample_fmts=fltp:channel_layouts=stereo[a{n}]")
        labels.append(f"[v{n}][a{n}]")

    video_out = "[vcat]" if hook_files else "[v]"
    audio_out = "[game]" if music else "[a]"
    parts.append(f"{''.join(labels)}concat=n={len(sources)}:v=1:a=1{video_out}{audio_out}")

    if hook_files:
        # Accroche : une ligne par drawtext (chacune centrée), fondu de sortie.
        end, fade = HOOK_SECONDS, HOOK_FADE
        alpha = f"if(lt(t\\,0.15)\\,t/0.15\\,if(lt(t\\,{end - fade:g})\\,1\\,max(0\\,({end:g}-t)/{fade:g})))"
        draws = []
        for i, textfile in enumerate(hook_files):
            draws.append(
                f"drawtext=fontfile={hook_font}:textfile={textfile}:expansion=none:fontsize={HOOK_FONT_SIZE}:"
                f"fontcolor=white:box=1:boxcolor=black@0.62:boxborderw=20:"
                f"x=(w-text_w)/2:y={HOOK_Y + i * HOOK_LINE_SPACING}:alpha='{alpha}':enable='lt(t,{end:g})'"
            )
        parts.append("[vcat]" + ",".join(draws) + "[v]")

    if not music:
        return ";".join(parts)
    # Musique de fond (dernière entrée, bouclée) : très bas volume, fondus d'entrée et de
    # sortie, mixée sous le son du jeu sans le baisser (normalize=0).
    total = sum(s.length for s in sources)
    fade_out = max(0.0, total - 2.0)
    parts.append(
        f"[{len(sources)}:a:0]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
        f"atrim=0:{total:.3f},asetpts=PTS-STARTPTS,volume={music_gain_value:g},"
        f"afade=t=in:d=1.5,afade=t=out:st={fade_out:.3f}:d=2[bgm]"
    )
    parts.append("[game][bgm]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]")
    return ";".join(parts)


def _find_font() -> Path | None:
    fonts = Path(r"C:\Windows\Fonts")
    for name in HOOK_FONTS:
        if (fonts / name).exists():
            return fonts / name
    return None


def prepare_hook(text: str | None, work_dir: Path) -> tuple[list[str], str] | None:
    """Écrit les lignes de l'accroche dans `work_dir` (chemins relatifs, sans « : » à échapper)."""
    from .captions import burnable
    if not text:
        return None
    text = burnable(text)
    lines = wrap_hook(text)
    font = _find_font()
    if not lines or font is None:
        if font is None:
            get_logger().warning("Aucune police trouvée pour l'accroche : vidéo sans titre incrusté.")
        return None
    work_dir.mkdir(parents=True, exist_ok=True)
    local_font = work_dir / ("hook_font" + font.suffix.lower())
    if not local_font.exists() or local_font.stat().st_size != font.stat().st_size:
        shutil.copy2(font, local_font)
    files = []
    for i, line in enumerate(lines):
        p = work_dir / f"hook_line{i}.txt"
        p.write_text(line, encoding="utf-8")
        files.append(p.name)
    return files, local_font.name


def render(sources: list[Source], dest: Path, cfg, guard, audio_track: int = 0,
           music: Path | None = None, music_offset: float = 0.0, hook: str | None = None,
           work_dir: Path | None = None) -> Path:
    """Encode un ou plusieurs clips (bout à bout, dans l'ordre) en 9:16 dans `dest`.

    Lève GameRunning si Valorant démarre pendant l'encodage (option stop_if_game_starts).
    """
    log = get_logger()
    ffmpeg = find_ffmpeg(cfg["ffmpeg_path"])
    dest.parent.mkdir(parents=True, exist_ok=True)
    work_dir = work_dir or dest.parent / "render_tmp"
    tmp = dest.with_name(dest.stem + ".part.mp4")
    threads = int(cfg["ffmpeg_threads"])
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    if threads > 0:   # limite aussi les filtres (flou, mise à l'échelle), pas seulement x264
        cmd += ["-filter_complex_threads", str(threads)]
    for src in sources:
        cmd += [*_seek_args(src.start, src.duration), "-i", str(src.path)]
    game_gain, gain = audio_gains(ffmpeg, sources, music, cfg, audio_track)
    if game_gain > 1.0001:
        log.info("Son du jeu remonté de %.1f dB (enregistrement Medal trop bas).", 20 * math.log10(game_gain))
    if music is not None:
        cmd += ["-stream_loop", "-1", *_seek_args(music_offset, None), "-i", str(music)]
        log.info("Musique de fond : %s (à %.0f s, %g dB sous le son du jeu, gain %.4f)", music.name,
                 music_offset, float(cfg["music_db_below_game"]), gain)
    hook_spec = prepare_hook(hook, work_dir) if (hook and cfg["hook_enabled"]) else None
    if hook_spec:
        log.info("Accroche incrustée (%g s) : %s", HOOK_SECONDS, hook)
    cmd += [
        "-filter_complex", build_filter(sources, cfg, audio_track, music=music is not None,
                                        music_gain_value=gain, game_gain_value=game_gain,
                                        hook_files=hook_spec[0] if hook_spec else None,
                                        hook_font=hook_spec[1] if hook_spec else None),
        "-map", "[v]", "-map", "[a]",
        "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
        "-c:v", "libx264", "-preset", str(cfg["video_preset"]), "-crf", str(cfg["video_crf"]),
        "-profile:v", "high", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        "-threads", str(threads), str(tmp),
    ]
    for src in sources:
        cut = f", extrait {src.start:.1f}-{src.start + src.length:.1f} s" if src.duration is not None else ""
        log.info("Montage 9:16 : %s (%dx%d @ %.2f fps, %.1f s%s)", src.path.name, src.info.width,
                 src.info.height, src.info.fps, src.length, cut)
    log.info("Rendu de %d clip(s), %.1f s au total -> %s", len(sources),
             sum(s.length for s in sources), dest.name)
    started = time.monotonic()
    work_dir.mkdir(parents=True, exist_ok=True)
    # Erreurs FFmpeg dans un fichier : un tuyau non lu se remplirait (clip abîmé = milliers
    # de lignes d'erreur) et bloquerait FFmpeg indéfiniment.
    err_path = work_dir / "ffmpeg_stderr.log"
    with err_path.open("wb") as err_fh:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=err_fh, cwd=str(work_dir),
                                creationflags=IDLE_PRIORITY | NO_WINDOW)
        try:
            while proc.poll() is None:
                guard.check()
                time.sleep(1)
        except BaseException:   # GameRunning, Ctrl+C... : on ne laisse ni FFmpeg ni fichier partiel
            proc.kill()
            proc.wait()
            tmp.unlink(missing_ok=True)
            raise
    try:
        err = err_path.read_bytes()[-4000:].decode("utf-8", "replace")
    except OSError:
        err = ""
    if proc.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise RenderError(f"FFmpeg a échoué ({proc.returncode}) : {err.strip()[:800]}")
    tmp.replace(dest)
    log.info("Montage terminé en %.0f s (%.1f Mo).", time.monotonic() - started,
             dest.stat().st_size / 1e6)
    return dest
