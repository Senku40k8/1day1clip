"""Chargement de la configuration (config.json fusionné avec les valeurs par défaut)."""

from __future__ import annotations

import copy
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Seule la 1re ligne est visible sous la vidéo : les hashtags sont repoussés plus bas
# par des lignes « vides » (caractère invisible U+2800, que TikTok ne supprime pas),
# donc cachés derrière « plus ».
BLANK_LINE = "\u2800"
DEFAULT_CAPTION = (
    "1 day 1 clip #{n}\n" + (BLANK_LINE + "\n") * 4 +
    "#valorant #valorantclips #valorantgaming #gaming #fps "
    "#valorantmoments #radiant #immortal #vct #pcgaming #gamer #fyp #foryou #viral #clip"
)

DEFAULTS: dict[str, Any] = {
    # --- Medal -------------------------------------------------------------
    "medal_profile_url": "",          # ex. https://medal.tv/u/TonPseudo (sert à choisir ta base Medal et à vérifier l'auteur)
    "medal_folder": "",               # vide = auto (réglage "ClipFolder" de Medal, puis C:\Medal, puis Videos\Medal)
    "medal_appdata_dir": "%APPDATA%\\Medal",
    "medal_category_id": "fW3AZxHf_c",  # identifiant Medal du jeu Valorant
    "game_keyword": "valorant",       # filtre sur les chemins pour le scan de dossier
    "prefer_edits": True,             # un montage (-trim-) remplace l'original du même moment
    "online_enabled": True,           # télécharge depuis Medal.tv les clips absents du disque
    "strict_order": True,             # ignore les clips plus anciens que le dernier clip publié
    "min_clip_seconds": 1.5,          # un clip plus court est ignoré (captures d'écran Medal = vidéos d'1 s)
    "min_video_seconds": 10,          # clips plus courts : on enchaîne les suivants jusqu'à cette durée (0 = jamais)
    # --- Planification -----------------------------------------------------
    "timezone": "Europe/Paris",       # fuseau des heures ci-dessous ("" = horloge du PC)
    "start_hour": 13,                 # premier essai à 13h00 (heure de Paris)
    "allowed_end_hour": 23,           # aucun post à partir de 23h00
    "first_clip_number": 0,           # numéro du tout premier clip (#0)
    "min_hours_between_posts": 8,
    "max_posts_per_day": 2,           # plafond absolu, atteint seulement en rattrapage
    "max_catch_up_days": 2,           # nombre max de jours manqués que l'on rattrape
    # --- Légende -----------------------------------------------------------
    "caption_template": DEFAULT_CAPTION,
    # --- Vidéo -------------------------------------------------------------
    "ffmpeg_path": "",                # vide = PATH puis binaire fourni par imageio-ffmpeg
    "video_layout": "fill",           # fill = plein écran téléphone (zoom + recadrage), blur = clip entier sur fond flouté
    "video_crf": 20,
    "video_preset": "medium",
    "video_max_fps": 60,
    "background_blur_sigma": 12,
    "background_brightness": -0.12,
    "ffmpeg_threads": 4,              # cœurs utilisés par FFmpeg (0 = tous) : 4 laisse de la marge au jeu
    "audio_track": 0,
    "music_enabled": True,            # musique de fond libre de droits, très bas volume
    "music_dir": "music",             # tes morceaux libres de droits ; vide = ambiance générée par le script
    "music_db_below_game": 20,        # la musique est 20 dB sous le son moyen du jeu (~10x plus faible)                 # piste audio Medal à garder (0 = piste par défaut)
    # --- TikTok ------------------------------------------------------------
    "tiktok_upload_url": "https://www.tiktok.com/tiktokstudio/upload?lang=en",
    "browser_channel": "msedge",      # msedge (installé avec Windows), chrome, ou "" pour Chromium de Playwright
    "browser_headless": False,
    "browser_offscreen": True,        # fenêtre de publication ouverte hors de l'écran (ne surgit pas en jeu)
    "hashtag_mode": "select",         # select = choisit la suggestion TikTok, plain = texte brut
    "upload_timeout_minutes": 15,
    "tiktok_check_wait_seconds": 90,  # attente max de la vérification TikTok avant de publier (0 = aucune)
    # --- Anti-lag ----------------------------------------------------------
    "game_processes": ["VALORANT.exe", "VALORANT-Win64-Shipping.exe"],
    "riot_client_process": "RiotClientServices.exe",
    "riot_client_always_blocks": False,
    "stop_if_game_starts": False,     # True = interrompt aussi un traitement en cours si une partie démarre  # True = bloque dès que le client Riot tourne (même dans la barre des tâches)
    # --- Chemins -----------------------------------------------------------
    "state_file": "state.json",
    "output_dir": "output",
    "temp_dir": "temp",
    "logs_dir": "logs",
    "browser_profile_dir": "browser_profile",
}


def _expand(value: str) -> str:
    return os.path.expandvars(os.path.expanduser(value))


@dataclass
class Config:
    data: dict[str, Any]
    path: Path | None

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def path_of(self, key: str) -> Path:
        """Chemin absolu pour une clé de chemin (relatif = relatif au dossier du projet)."""
        p = Path(_expand(str(self.data[key])))
        return p if p.is_absolute() else PROJECT_ROOT / p

    @property
    def medal_appdata(self) -> Path:
        return Path(_expand(self.data["medal_appdata_dir"]))


def load_config(path: str | os.PathLike | None = None) -> Config:
    """Charge config.json (ou le chemin donné) par-dessus les valeurs par défaut."""
    data = copy.deepcopy(DEFAULTS)
    cfg_path = Path(path) if path else PROJECT_ROOT / "config.json"
    if cfg_path.exists():
        with cfg_path.open(encoding="utf-8") as fh:
            user = json.load(fh)
        unknown = [k for k in user if k not in DEFAULTS and not k.startswith("_")]
        if unknown:
            raise ValueError(f"Clés inconnues dans {cfg_path.name} : {', '.join(unknown)}")
        data.update({k: v for k, v in user.items() if not k.startswith("_")})
    else:
        cfg_path = None
    for key in ("start_hour", "allowed_end_hour"):
        if not 0 <= int(data[key]) <= 23:
            raise ValueError(f"{key} doit être entre 0 et 23")
    if data["timezone"]:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        try:
            ZoneInfo(data["timezone"])
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"Fuseau horaire inconnu : {data['timezone']} (pip install tzdata ?)") from exc
    return Config(data, cfg_path)
