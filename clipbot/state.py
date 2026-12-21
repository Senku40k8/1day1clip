"""Suivi d'état persistant (state.json) : file d'attente, numéro de clip, historique."""

from __future__ import annotations

import json
import os
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

MAX_EVENTS = 300

# Fuseau des règles de publication (config "timezone", ex. Europe/Paris).
# None = fuseau de l'horloge Windows.
_TZ: ZoneInfo | None = None


def set_timezone(name: str | None) -> None:
    global _TZ
    _TZ = ZoneInfo(name) if name else None


def now_local() -> datetime:
    """Heure actuelle dans le fuseau configuré (heure de Paris par défaut)."""
    return datetime.now(_TZ) if _TZ else datetime.now().astimezone()


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    dt = datetime.fromisoformat(value)
    return dt.astimezone(_TZ) if _TZ else dt.astimezone()


class State:
    """Enveloppe autour du JSON. Écriture atomique (fichier temporaire + remplacement)."""

    def __init__(self, path: Path, data: dict[str, Any] | None = None, first_number: int = 0):
        self.path = path
        self.data: dict[str, Any] = data or {}
        self.data.setdefault("clip_number", first_number)  # numéro du PROCHAIN clip publié
        self.data.setdefault("last_post_at", None)
        self.data.setdefault("anchor", None)          # {"day": "AAAA-MM-JJ", "clip_number": N}
        self.data.setdefault("published", [])
        self.data.setdefault("skipped", [])
        self.data.setdefault("events", [])

    # --- chargement / sauvegarde ------------------------------------------
    @classmethod
    def load(cls, path: Path, first_number: int = 0) -> "State":
        if path.exists():
            with path.open(encoding="utf-8") as fh:
                return cls(path, json.load(fh), first_number)
        return cls(path, first_number=first_number)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(self.data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    # --- accès pratiques (utilisés par policy.decide) ----------------------
    @property
    def clip_number(self) -> int:
        return int(self.data["clip_number"])

    @property
    def last_post_at(self) -> datetime | None:
        return _parse_dt(self.data["last_post_at"])

    @property
    def anchor(self) -> tuple[date, int] | None:
        a = self.data.get("anchor")
        if not a:
            return None
        return date.fromisoformat(a["day"]), int(a["clip_number"])

    @property
    def posted_times(self) -> list[datetime]:
        return [t for t in (_parse_dt(p.get("posted_at")) for p in self.data["published"]) if t]

    def known_keys(self) -> set[str]:
        """Toutes les clés (et alias) des clips déjà publiés ou écartés."""
        keys: set[str] = set()
        for entry in self.data["published"] + self.data["skipped"]:
            keys.update(entry.get("keys", []))
        return keys

    def last_published_recorded_at(self) -> datetime | None:
        times = [_parse_dt(p.get("recorded_at")) for p in self.data["published"]]
        times = [t for t in times if t]
        return max(times) if times else None

    # --- mutations -----------------------------------------------------------
    def log_event(self, level: str, message: str) -> None:
        self.data["events"].append({"at": now_local().isoformat(timespec="seconds"),
                                    "level": level, "message": message})
        del self.data["events"][:-MAX_EVENTS]

    def record_publish(self, segments, posted_at: datetime, day: date, confirmed: bool,
                       new_anchor: tuple[date, int] | None, caption: str) -> int:
        """Enregistre une vidéo publiée (un clip ou plusieurs clips courts enchaînés).

        Les clés de TOUS les clips utilisés sont enregistrées : aucun ne sera réutilisé.
        `recorded_at` est celui du clip le plus récent (pour l'ordre strict).
        """
        number = self.clip_number
        clips = [s.clip for s in segments]
        keys: set[str] = set()
        for c in clips:
            keys |= c.keys
        self.data["published"].append({
            "number": number,
            "posted_at": posted_at.isoformat(timespec="seconds"),
            "publishing_day": day.isoformat(),
            "recorded_at": max(c.recorded_at for c in clips).isoformat(timespec="seconds"),
            "key": clips[0].key,
            "keys": sorted(keys),
            "duration": round(sum(s.duration for s in segments), 2),
            "clips": [{
                "key": s.clip.key,
                "recorded_at": s.clip.recorded_at.isoformat(timespec="seconds"),
                "source": s.clip.source,
                "path": str(s.clip.path) if s.clip.path else None,
                "medal_id": s.clip.remote_id,
                "duration": round(s.duration, 2),
            } for s in segments],
            "caption": caption,
            "confirmed": confirmed,
        })
        if new_anchor is not None:
            self.data["anchor"] = {"day": new_anchor[0].isoformat(), "clip_number": new_anchor[1]}
        elif self.data["anchor"] is None:
            self.data["anchor"] = {"day": day.isoformat(), "clip_number": number}
        self.data["clip_number"] = number + 1
        self.data["last_post_at"] = posted_at.isoformat(timespec="seconds")
        return number

    def record_skip(self, clip, reason: str) -> None:
        self.data["skipped"].append({
            "at": now_local().isoformat(timespec="seconds"),
            "key": clip.key,
            "keys": sorted(clip.keys),
            "recorded_at": clip.recorded_at.isoformat(timespec="seconds"),
            "reason": reason,
        })
