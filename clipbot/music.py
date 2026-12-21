"""Musique de fond (très bas volume).

- Si le dossier `music_dir` contient des morceaux (mp3, m4a, wav, ogg, flac, aac),
  ils sont utilisés à tour de rôle (un par vidéo, selon le numéro du clip).
  Mets-y uniquement des musiques libres de droits (ex. bibliothèque audio YouTube,
  Pixabay Music, morceaux CC0).
- Sinon, une nappe d'ambiance est générée par le script lui-même (accords doux +
  petit arpège) : aucune œuvre de tiers, donc aucun droit d'auteur. Elle est créée
  une seule fois dans temp/music/.
"""

from __future__ import annotations

import math
import wave
from array import array
from pathlib import Path

from .logs import get_logger

AUDIO_EXT = {".mp3", ".m4a", ".wav", ".ogg", ".flac", ".aac", ".opus"}
GENERATED_NAME = "ambient_pad_v1.wav"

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
        # nappe : sinus doux, attaque lente, léger trémolo
        env = _note_env(tb, bar, 0.6, 0.6)
        trem = 0.85 + 0.15 * math.sin(two_pi * 0.25 * t)
        pad_l = pad_r = 0.0
        for k, f in enumerate(chord):
            amp = 0.11 if k == 0 else 0.07
            pad_l += amp * math.sin(two_pi * f * t)
            pad_r += amp * math.sin(two_pi * (f * 1.003) * t)
        pad_l *= env * trem
        pad_r *= env * trem
        # arpège : une note par demi-temps, décroissance rapide (son « pluck »)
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


def pick_track(cfg, temp_dir: Path, number: int) -> Path | None:
    """Morceau à utiliser pour la vidéo n° `number`, ou None si la musique est désactivée."""
    if not cfg["music_enabled"]:
        return None
    folder = cfg.path_of("music_dir")
    tracks = sorted(p for p in folder.glob("*") if p.suffix.lower() in AUDIO_EXT) if folder.is_dir() else []
    if tracks:
        return tracks[number % len(tracks)]
    generated = temp_dir / "music" / GENERATED_NAME
    if not generated.exists():
        get_logger().info("Création de la musique d'ambiance (une seule fois)...")
        generate_ambient(generated)
    return generated
