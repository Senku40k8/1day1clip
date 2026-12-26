"""Chargement de la configuration (config.json fusionné avec les valeurs par défaut)."""

from __future__ import annotations

import copy
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent

PLATFORMS = ("tiktok", "youtube", "instagram", "facebook")
# 5 hashtags par plateforme (TikTok et Instagram ignorent les suivants) : le dernier
# est propre à chaque plateforme.
DEFAULT_HASHTAGS = {
    "tiktok": ["valorant", "valorantclips", "valorantmoments", "fps", "fyp"],
    "youtube": ["valorant", "valorantclips", "valorantmoments", "fps", "shorts"],
    "instagram": ["valorant", "valorantclips", "valorantmoments", "fps", "reels"],
    "facebook": ["valorant", "valorantclips", "valorantmoments", "fps", "reels"],
}

# Clés des anciennes versions, ignorées (un vieux config.json ne doit pas bloquer les publications).
OBSOLETE_KEYS = {"caption_template"}   # remplacée par hashtags + caption_blank_lines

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
    "max_video_seconds": 60,          # vidéo plus longue : on garde la minute la plus intense (0 = jamais)
    "blacklist_file": "blacklist.txt",  # clips à ne jamais publier (un ID Medal ou nom de fichier par ligne)
    # --- Légende -----------------------------------------------------------
    # 1re ligne visible « 1 day 1 clip #N – titre Medal », hashtags cachés plus bas
    # derrière des lignes invisibles (U+2800).
    "hashtags": DEFAULT_HASHTAGS,
    "caption_blank_lines": 4,
    "hook_enabled": False,            # titre Medal incrusté dans les 3 premières secondes (le titre reste dans la légende)
    # --- Vidéo -------------------------------------------------------------
    "ffmpeg_path": "",                # vide = PATH puis binaire fourni par imageio-ffmpeg
    "video_layout": "fill",           # fill = plein écran téléphone (zoom + recadrage), blur = clip entier sur fond flouté
    "video_crf": 20,
    "video_preset": "medium",
    "video_max_fps": 60,
    "background_blur_sigma": 12,
    "background_brightness": -0.12,
    "ffmpeg_threads": 4,              # cœurs utilisés par FFmpeg (0 = tous) : 4 laisse de la marge au jeu
    "killfeed_overlay": True,         # recopie le kill feed (coupé par le plein écran) en haut à droite
    "audio_track": 0,                 # piste audio Medal à garder (0 = piste par défaut)
    "music_enabled": True,            # musique de fond libre de droits, très bas volume
    "music_dir": "music",             # morceaux CC0 (music/sources.json) ; vide = ambiance générée
    "game_audio_target_db": -24,      # son du jeu remonté vers ce volume moyen s'il est plus bas (0 = jamais)
    "music_db_below_game": 19,        # la musique est 19 dB sous le son moyen du jeu (après remontée)
    # --- Plateformes --------------------------------------------------------
    # TikTok publie le clip du jour ; les autres reprennent les mêmes vidéos (même
    # numéro) et rattrapent leur retard à 2 par jour maximum. À activer une fois le
    # compte de chaque plateforme renseigné ci-dessous (sinon publication refusée).
    "platforms": ["tiktok"],          # ex. ["tiktok", "youtube", "instagram", "facebook"]
    "secondary_max_posts_per_day": 2,
    "secondary_min_hours_between_posts": 2,
    # Comptes autorisés : la publication est REFUSÉE si le compte actif n'est pas celui-ci.
    "youtube_channel_id": "",         # ex. UCxxxxxxxx (Studio -> Personnalisation -> URL de la chaîne)
    "youtube_notify_subscribers": False,  # False = décoche « Publier dans le flux Abonnements »
    "instagram_account": "",          # nom du compte Instagram de publication (sans @)
    "instagram_forbidden_accounts": [],   # comptes sur lesquels ne JAMAIS publier
    "facebook_page_id": "",           # ID de la Page (profile.php?id=...) : publication en tant que Page
    "facebook_page_name": "",
    "notifications": True,            # petite fenêtre en bas à droite après une publication ou un problème
    "wait_network_seconds": 90,       # au réveil du PC, attente du Wi-Fi avant de commencer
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
    "riot_client_always_blocks": False,   # True = bloque dès que le client Riot tourne (même dans la barre des tâches)
    "stop_if_game_starts": False,     # True = interrompt aussi un traitement en cours si une partie démarre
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


def _tag_list(value) -> list[str]:
    """« #a #b », « a, b » ou ["#a", "b"] -> ["a", "b"]."""
    items = re.split(r"[\s,;]+", value) if isinstance(value, str) else list(value)
    return [str(t).strip().lstrip("#") for t in items if str(t).strip().lstrip("#")]


def load_config(path: str | os.PathLike | None = None) -> Config:
    """Charge config.json (ou le chemin donné) par-dessus les valeurs par défaut."""
    data = copy.deepcopy(DEFAULTS)
    cfg_path = Path(path) if path else PROJECT_ROOT / "config.json"
    if cfg_path.exists():
        with cfg_path.open(encoding="utf-8") as fh:
            user = json.load(fh)
        unknown = [k for k in user if k not in DEFAULTS and k not in OBSOLETE_KEYS and not k.startswith("_")]
        if unknown:
            raise ValueError(f"Clés inconnues dans {cfg_path.name} : {', '.join(unknown)}")
        data.update({k: v for k, v in user.items() if k in DEFAULTS})
    else:
        cfg_path = None
    for key in ("start_hour", "allowed_end_hour"):
        if not 0 <= int(data[key]) <= 23:
            raise ValueError(f"{key} doit être entre 0 et 23")
    platforms = [str(p).lower() for p in data["platforms"]]
    unknown = [p for p in platforms if p not in PLATFORMS]
    if unknown:
        raise ValueError(f"Plateforme inconnue dans platforms : {', '.join(unknown)} (choix : {', '.join(PLATFORMS)})")
    data["platforms"] = platforms
    tags = copy.deepcopy(DEFAULT_HASHTAGS)
    if isinstance(data["hashtags"], dict):
        wrong = [p for p in data["hashtags"] if p not in PLATFORMS]
        if wrong:
            raise ValueError(f"Plateforme inconnue dans hashtags : {', '.join(wrong)}")
        tags.update({p: _tag_list(v) for p, v in data["hashtags"].items()})
    elif isinstance(data["hashtags"], (list, str)):   # une seule liste pour toutes les plateformes
        tags = {p: _tag_list(data["hashtags"]) for p in PLATFORMS}
    else:
        raise ValueError("hashtags doit être une liste ou un objet {plateforme: liste}")
    data["hashtags"] = tags
    account = str(data["instagram_account"]).strip().lstrip("@").lower()
    forbidden = [str(a).strip().lstrip("@").lower() for a in data["instagram_forbidden_accounts"]]
    if account and account in forbidden:
        raise ValueError(f"instagram_account ({account}) figure dans instagram_forbidden_accounts")
    data["instagram_account"], data["instagram_forbidden_accounts"] = account, forbidden
    data["facebook_page_id"] = str(data["facebook_page_id"]).strip()
    if data["facebook_page_id"] and not data["facebook_page_id"].isdigit():
        raise ValueError("facebook_page_id doit être l'identifiant numérique de la Page")
    data["youtube_channel_id"] = str(data["youtube_channel_id"]).strip()
    if data["timezone"]:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        try:
            ZoneInfo(data["timezone"])
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"Fuseau horaire inconnu : {data['timezone']} (pip install tzdata ?)") from exc
    return Config(data, cfg_path)
