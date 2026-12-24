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
        self.data.setdefault("platforms", {})       # YouTube, Instagram, Facebook (TikTok = "published")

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

    # --- autres plateformes (mêmes vidéos, même numéro que TikTok) ------------------
    def platform(self, name: str) -> dict[str, Any]:
        p = self.data["platforms"].setdefault(name, {})
        p.setdefault("posted", [])
        p.setdefault("skipped", [])
        return p

    def published_entry(self, number: int) -> dict[str, Any] | None:
        return next((p for p in self.data["published"] if int(p["number"]) == number), None)

    def platform_done(self, name: str) -> set[int]:
        p = self.platform(name)
        return {int(e["number"]) for e in p["posted"]} | {int(e["number"]) for e in p["skipped"]}

    def platform_pending(self, name: str) -> list[int]:
        """Numéros déjà publiés sur TikTok mais pas encore sur `name`, du plus ancien au plus récent."""
        done = self.platform_done(name)
        return sorted({int(p["number"]) for p in self.data["published"]} - done)

    def platform_posted_times(self, name: str) -> list[datetime]:
        return [t for t in (_parse_dt(e.get("posted_at")) for e in self.platform(name)["posted"]) if t]

    def platform_last_post_at(self, name: str) -> datetime | None:
        times = self.platform_posted_times(name)
        return max(times) if times else None

    def record_platform_post(self, name: str, number: int, posted_at: datetime, confirmed: bool,
                             url: str | None = None) -> None:
        if number in self.platform_done(name):     # jamais deux entrées pour la même vidéo
            return
        self.platform(name)["posted"].append({
            "number": number, "posted_at": posted_at.isoformat(timespec="seconds"),
            "confirmed": confirmed, "url": url,
        })
        self.clear_failure(name)
        self.clear_submitting(name)

    def record_platform_skip(self, name: str, number: int, reason: str) -> None:
        if number in self.platform_done(name):
            return
        self.platform(name)["skipped"].append({
            "number": number, "at": now_local().isoformat(timespec="seconds"), "reason": reason})
        self.clear_failure(name)
        self.clear_submitting(name)

    # --- clic final en cours (anti-doublon si le programme s'arrête juste après) ----------
    def mark_submitting(self, name: str, number: int) -> None:
        """Noté (et sauvegardé par l'appelant) juste AVANT le clic final sur Publier/Partager."""
        self.data.setdefault("submitting", {})[name] = {
            "number": number, "at": now_local().isoformat(timespec="seconds")}

    def submitting(self, name: str) -> tuple[int, datetime | None] | None:
        s = self.data.get("submitting", {}).get(name)
        if not s:
            return None
        return int(s["number"]), _parse_dt(s.get("at"))

    def clear_submitting(self, name: str) -> None:
        self.data.setdefault("submitting", {}).pop(name, None)

    # --- échecs consécutifs (toutes plateformes, TikTok compris) -------------------
    def record_failure(self, name: str, number: int, error: str) -> int:
        """Compte les échecs consécutifs sur la même vidéo. Renvoie le nombre d'échecs."""
        failures = self.data.setdefault("failures", {})
        f = failures.get(name) or {}
        count = int(f.get("count", 0)) + 1 if f.get("number") == number else 1
        failures[name] = {"number": number, "count": count, "error": error[:500],
                          "at": now_local().isoformat(timespec="seconds")}
        return count

    def failure(self, name: str) -> tuple[int, datetime | None, str]:
        f = self.data.get("failures", {}).get(name) or {}
        return int(f.get("count", 0)), _parse_dt(f.get("at")), str(f.get("error", ""))

    def clear_failure(self, name: str) -> None:
        self.data.setdefault("failures", {}).pop(name, None)

    def record_publish(self, segments, posted_at: datetime, day: date, confirmed: bool,
                       new_anchor: tuple[date, int] | None, caption: str, title: str | None = None) -> int:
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
                "start": round(s.start, 3),
                "title": s.clip.title,
            } for s in segments],
            "title": title,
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
