"""Modèle de clip + construction de la file d'attente (déduplication et tri chronologique)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path


@dataclass
class Clip:
    key: str                      # identifiant stable enregistré dans state.json
    recorded_at: datetime         # date d'enregistrement (fuseau local)
    source: str                   # "local" (fichier sur le disque) ou "online" (Medal.tv)
    moment: str                   # identifiant du « moment » : original + ses montages
    path: Path | None = None
    remote_id: str | None = None  # ID du clip sur Medal.tv
    local_id: str | None = None   # ID local de l'app Medal
    is_edit: bool = False         # montage (trim / export de l'éditeur)
    edited_at: float = 0.0        # date du montage (pour garder le plus récent)
    keys: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        self.keys.add(self.key)
        self.keys.add("moment:" + self.moment)
        if self.remote_id:
            self.keys.add("medal:" + self.remote_id)
        if self.local_id:
            self.keys.add("local:" + self.local_id)
        if self.path:
            self.keys.add("file:" + self.path.stem.lower())

    @property
    def label(self) -> str:
        name = self.path.name if self.path else f"medal.tv/{self.remote_id}"
        kind = "montage" if self.is_edit else "original"
        return f"{name} ({kind}, enregistré le {self.recorded_at:%d/%m/%Y %H:%M}, {self.source})"


def _preference(clip: Clip, prefer_edits: bool) -> tuple:
    edit_rank = 0 if clip.is_edit == prefer_edits else 1
    return (edit_rank, 0 if clip.source == "local" else 1, -clip.edited_at)


def build_queue(clips: list[Clip], prefer_edits: bool = True) -> list[Clip]:
    """Fusionne les doublons et trie du plus ancien au plus récent.

    Doublons détectés :
      - même ID Medal (local et en ligne) ;
      - même ID local / même fichier ;
      - même « moment » : un original et ses montages -> un seul est gardé
        (le montage le plus récent si prefer_edits), placé à la date de l'original.
    """
    # 1) union des clips qui partagent un identifiant (ID Medal, ID local, fichier, moment)
    parent: dict[int, int] = {}

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    owner: dict[str, int] = {}
    for i, clip in enumerate(clips):
        parent[i] = i
        for k in clip.keys:
            if k in owner:
                parent[find(i)] = find(owner[k])
            else:
                owner[k] = i

    groups: dict[int, list[Clip]] = {}
    for i, clip in enumerate(clips):
        groups.setdefault(find(i), []).append(clip)

    # 2) un représentant par groupe
    queue: list[Clip] = []
    for members in groups.values():
        best = min(members, key=lambda c: _preference(c, prefer_edits))
        for other in members:
            best.keys |= other.keys
        best.recorded_at = min(m.recorded_at for m in members)
        queue.append(best)

    queue.sort(key=lambda c: (c.recorded_at, c.key))
    return queue


def pending(queue: list[Clip], known_keys: set[str], last_recorded: datetime | None,
            strict_order: bool) -> list[Clip]:
    """Clips restant à publier, dans l'ordre."""
    out = []
    for clip in queue:
        if clip.keys & known_keys:
            continue
        if strict_order and last_recorded is not None and clip.recorded_at <= last_recorded:
            continue
        out.append(clip)
    return out


@dataclass
class Segment:
    """Un clip prêt à monter : fichier sur le disque + durée mesurée."""
    clip: Clip
    path: Path
    duration: float
    info: object = None           # video.MediaInfo
    downloaded: bool = False      # fichier temporaire à supprimer après publication


class Compilation:
    """Une vidéo TikTok : un clip, ou plusieurs clips courts mis bout à bout.

    Les clips sont ajoutés dans l'ordre chronologique jusqu'à atteindre
    `min_seconds`. Un clip déjà présent (même clé, même moment, même ID Medal)
    est refusé : aucun clip n'apparaît deux fois.
    """

    def __init__(self, min_seconds: float):
        self.min_seconds = max(0.0, float(min_seconds))
        self.segments: list[Segment] = []
        self.keys: set[str] = set()

    @property
    def total(self) -> float:
        return sum(s.duration for s in self.segments)

    @property
    def complete(self) -> bool:
        return bool(self.segments) and self.total >= self.min_seconds

    def overlaps(self, clip: Clip) -> bool:
        return bool(clip.keys & self.keys)

    def add(self, segment: Segment) -> bool:
        if self.overlaps(segment.clip):
            return False
        self.segments.append(segment)
        self.keys |= segment.clip.keys
        return True

    @property
    def clips(self) -> list[Clip]:
        return [s.clip for s in self.segments]

    @property
    def label(self) -> str:
        if len(self.segments) == 1:
            return self.segments[0].clip.label
        return f"compilation de {len(self.segments)} clips ({self.total:.1f} s) : " + " + ".join(
            s.clip.label for s in self.segments)
