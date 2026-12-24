"""Musique de fond (très bas volume), variée d'une vidéo à l'autre.

- Le dossier `music_dir` (music/) contient des morceaux libres de droits (CC0,
  domaine public). music/sources.json liste leur origine (OpenGameArt.org) : un
  morceau absent est re-téléchargé et vérifié (empreinte SHA-256).
- Ordre : tous les morceaux passent une fois, dans un ordre mélangé, avant qu'un
  morceau ne revienne (nouveau mélange à chaque tour, jamais deux fois de suite).
  Chaque vidéo démarre le morceau à un endroit différent.
- Tout autre fichier audio déposé dans music/ entre aussi dans la rotation.
- Dossier vide et pas de sources : une nappe d'ambiance est générée par le script
  (aucune œuvre de tiers), une seule fois, dans temp/music/.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
import subprocess
import wave
from array import array
from pathlib import Path

from .logs import get_logger

AUDIO_EXT = {".mp3", ".m4a", ".wav", ".ogg", ".flac", ".aac", ".opus"}
SOURCES_FILE = "sources.json"
GENERATED_NAME = "ambient_pad_v1.wav"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

RATE = 22050
BPM = 80
BEAT = 60 / BPM
# Progression la mineur - fa - do - sol, 4 temps chacun (fréquences en Hz)
CHORDS = [
    (110.00, 220.00, 261.63, 329.63),   # Am
    (87.31, 174.61, 220.00, 261.63),    # F
    (130.81, 196.00, 261.63, 329.63),   # C
    (98.00, 196.00, 246.94, 293.66),    # G
]


def _note_env(t: float, length: float, attack: float, release: float) -> float:
    if t < 0 or t > length:
        return 0.0
    if t < attack:
        return t / attack
    if t > length - release:
        return max(0.0, (length - t) / release)
    return 1.0


def generate_ambient(dest: Path, loops: int = 2) -> Path:
    """Crée une boucle d'ambiance stéréo (~24 s) en WAV 16 bits."""
    bar = 4 * BEAT
    total = bar * len(CHORDS) * loops
    n = int(total * RATE)
    left = array("h", bytes(2 * n))
    right = array("h", bytes(2 * n))
    two_pi = 2 * math.pi
    for i in range(n):
        t = i / RATE
        bar_idx = int(t // bar) % len(CHORDS)
        tb = t % bar
        chord = CHORDS[bar_idx]
        env = _note_env(tb, bar, 0.6, 0.6)
        trem = 0.85 + 0.15 * math.sin(two_pi * 0.25 * t)
        pad_l = pad_r = 0.0
        for k, f in enumerate(chord):
            amp = 0.11 if k == 0 else 0.07
            pad_l += amp * math.sin(two_pi * f * t)
            pad_r += amp * math.sin(two_pi * (f * 1.003) * t)
        pad_l *= env * trem
        pad_r *= env * trem
        step = BEAT / 2
        idx = int(tb // step)
        tn = tb - idx * step
        f = chord[1:][idx % 3] * 2
        pluck = 0.06 * math.exp(-tn * 6) * math.sin(two_pi * f * tn) * min(1.0, tn * 200)
        left[i] = int(max(-1.0, min(1.0, pad_l + pluck * 0.8)) * 32767 * 0.9)
        right[i] = int(max(-1.0, min(1.0, pad_r + pluck)) * 32767 * 0.9)
    frames = array("h", bytes(4 * n))
    frames[0::2] = left
    frames[1::2] = right
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".part.wav")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(frames.tobytes())
    tmp.replace(dest)
    return dest


# --- morceaux CC0 -----------------------------------------------------------------
def load_sources(folder: Path) -> list[dict]:
    path = folder / SOURCES_FILE
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        get_logger().warning("music/%s illisible : %s", SOURCES_FILE, exc)
        return []
    tracks = data.get("tracks", []) if isinstance(data, dict) else []
    return [t for t in tracks if isinstance(t, dict) and t.get("file") and t.get("url") and t.get("sha256")
            and "/" not in t["file"] and "\\" not in t["file"]]


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_tracks(folder: Path) -> int:
    """Re-télécharge les morceaux listés dans sources.json qui manquent. Renvoie le nombre ajouté."""
    import requests
    log = get_logger()
    added = 0
    for entry in load_sources(folder):
        dest = folder / entry["file"]
        if dest.exists() and (not entry.get("bytes") or dest.stat().st_size == int(entry["bytes"])):
            continue
        part = dest.with_name(dest.name + ".part")
        for attempt in range(3):
            try:
                with requests.get(entry["url"], stream=True, timeout=(15, 120),
                                  headers={"User-Agent": "1day1clip-music/1.0"}) as r:
                    r.raise_for_status()
                    with part.open("wb") as fh:
                        for chunk in r.iter_content(1 << 20):
                            fh.write(chunk)
                if _sha256(part) != entry["sha256"]:
                    raise ValueError("empreinte SHA-256 différente")
                part.replace(dest)
                added += 1
                log.info("Musique téléchargée : %s (%s, CC0)", entry["file"], entry.get("author", "?"))
                break
            except Exception as exc:
                part.unlink(missing_ok=True)
                if attempt == 2:
                    log.warning("Musique %s indisponible : %s", entry["file"], exc)
    return added


def list_tracks(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    return sorted((p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXT),
                  key=lambda p: p.name.lower())


def rotation(tracks: list, number: int):
    """Morceau de la vidéo n° `number` : chaque tour passe tous les morceaux, mélangés."""
    k = len(tracks)
    if k == 0:
        return None
    if k == 1:
        return tracks[0]
    cycle, pos = divmod(number, k)

    def order(c: int) -> list:
        o = list(tracks)
        random.Random(f"1day1clip-music-{c}").shuffle(o)
        return o

    current = order(cycle)
    if cycle > 0 and current[0] == order(cycle - 1)[-1]:
        current[0], current[1] = current[1], current[0]   # jamais le même morceau deux fois de suite
    return current[pos]


def audio_duration(ffmpeg: str, path: Path) -> float:
    proc = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", proc.stderr)
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else 0.0


def start_offset(number: int, track_seconds: float, video_seconds: float) -> float:
    """Point de départ dans le morceau (varie d'une vidéo à l'autre, garde de quoi finir)."""
    room = track_seconds - video_seconds - 3.0
    if room <= 5:
        return 0.0
    room = min(room, track_seconds * 0.6)
    return round(random.Random(f"1day1clip-offset-{number}").uniform(0, room), 1)


def pick_track(cfg, temp_dir: Path, number: int, video_seconds: float = 30.0) -> tuple[Path, float] | None:
    """(morceau, départ en secondes) pour la vidéo n° `number`, ou None si la musique est désactivée."""
    if not cfg["music_enabled"]:
        return None
    folder = cfg.path_of("music_dir")
    if load_sources(folder):
        try:
            ensure_tracks(folder)
        except Exception as exc:  # pas de réseau : on fait avec les morceaux présents
            get_logger().warning("Vérification des musiques impossible : %s", exc)
    tracks = list_tracks(folder)
    if tracks:
        from .video import find_ffmpeg
        track = rotation(tracks, number)
        offset = start_offset(number, audio_duration(find_ffmpeg(cfg["ffmpeg_path"]), track), video_seconds)
        return track, offset
    generated = temp_dir / "music" / GENERATED_NAME
    if not generated.exists():
        get_logger().info("Création de la musique d'ambiance (une seule fois)...")
        generate_ambient(generated)
    return generated, 0.0
