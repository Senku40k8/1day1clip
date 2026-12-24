"""Règles de publication : fenêtre horaire, 1 clip/jour, rattrapage et délai minimum.

Tout est en fonctions pures (testables) : on leur passe l'heure courante et l'état.

Notion de « jour de publication » : la fenêtre (ex. 12h00 -> 01h00) peut chevaucher minuit.
Un post à 00h30 le 22 compte donc pour le jour du 21. La bascule d'un jour au
suivant se fait à la fin de la fenêtre (01h00) : la période fermée 01h-12h porte
déjà la date de la fenêtre qui va s'ouvrir.

Rattrapage : un « ancrage » relie un numéro de clip à un jour (le clip #1 est dû
le jour du premier post). Le jour J, le numéro dû est donc ancre + (J - jour ancre).
S'il manque des clips (jour manqué), on en poste un de plus, en respectant le
délai minimum entre deux posts (8 h). Si ce délai sort de la fenêtre, la suite
part naturellement au lendemain.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta


@dataclass(frozen=True)
class Rules:
    start_hour: int = 12
    end_hour: int = 1
    min_hours_between_posts: float = 8
    max_posts_per_day: int = 2
    max_catch_up_days: int = 2

    @classmethod
    def from_config(cls, cfg) -> "Rules":
        return cls(
            start_hour=int(cfg["start_hour"]),
            end_hour=int(cfg["allowed_end_hour"]),
            min_hours_between_posts=float(cfg["min_hours_between_posts"]),
            max_posts_per_day=int(cfg["max_posts_per_day"]),
            max_catch_up_days=int(cfg["max_catch_up_days"]),
        )


@dataclass
class Decision:
    allowed: bool
    reason: str
    day: date
    owed: int = 0
    next_eligible: datetime | None = None
    new_anchor: tuple[date, int] | None = None  # ancrage à enregistrer si on publie


def _rollover_hours(rules: Rules) -> int:
    """Heure de bascule du jour de publication (début de la période fermée)."""
    if rules.end_hour <= rules.start_hour:   # fenêtre qui passe minuit (ex. 12h -> 1h)
        return rules.end_hour
    return rules.end_hour - 24               # fenêtre dans la journée (ex. 12h -> 23h)


def publishing_day(t: datetime, rules: Rules) -> date:
    return (t - timedelta(hours=_rollover_hours(rules))).date()


def in_window(t: datetime, rules: Rules) -> bool:
    h = t.hour + t.minute / 60 + t.second / 3600
    s, e = rules.start_hour, rules.end_hour
    if s == e:
        return True
    if s < e:
        return s <= h < e
    return h >= s or h < e


def next_window_start(t: datetime, rules: Rules) -> datetime:
    """Prochain instant >= t qui est dans la fenêtre."""
    if in_window(t, rules):
        return t
    candidate = t.replace(hour=rules.start_hour, minute=0, second=0, microsecond=0)
    if candidate < t:
        candidate += timedelta(days=1)
    return candidate


def decide(now: datetime, state, rules: Rules, force: bool = False) -> Decision:
    """Dit si l'on peut publier maintenant, et pourquoi.

    `state` doit exposer : clip_number, anchor (tuple[date, int] | None),
    last_post_at (datetime | None) et posted_times (liste de datetime).
    """
    today = publishing_day(now, rules)
    posts_today = sum(1 for t in state.posted_times if publishing_day(t, rules) == today)

    # Combien de clips sont « dus » aujourd'hui (rattrapage compris) ?
    new_anchor = None
    if state.anchor is None:
        owed = 0 if posts_today else 1
    else:
        anchor_day, anchor_number = state.anchor
        due_number = anchor_number + (today - anchor_day).days
        owed = due_number - state.clip_number + 1
        if owed - 1 > rules.max_catch_up_days:
            # Absence trop longue : on ne rattrape que max_catch_up_days jours.
            owed = rules.max_catch_up_days + 1
            new_anchor = (today, state.clip_number + rules.max_catch_up_days)

    if force:
        return Decision(True, "--force : règles horaires ignorées", today, max(owed, 1), now, new_anchor)

    if not in_window(now, rules):
        return Decision(False, f"hors fenêtre de publication ({rules.start_hour:02d}h00 -> "
                               f"{rules.end_hour:02d}h00)", today, owed,
                        next_window_start(now, rules), new_anchor)
    if owed <= 0:
        return Decision(False, f"clip du jour déjà publié (prochain : #{state.clip_number})",
                        today, owed, None, new_anchor)
    if posts_today >= rules.max_posts_per_day:
        return Decision(False, f"plafond anti-spam atteint ({posts_today} posts aujourd'hui)",
                        today, owed, None, new_anchor)
    if state.last_post_at is not None:
        earliest = state.last_post_at + timedelta(hours=rules.min_hours_between_posts)
        if now < earliest:
            nxt = earliest if in_window(earliest, rules) else next_window_start(earliest, rules)
            return Decision(False, f"délai minimum de {rules.min_hours_between_posts:g} h entre deux "
                                   f"posts (dernier à {state.last_post_at:%H:%M})", today, owed, nxt, new_anchor)
    label = "rattrapage d'un jour manqué" if owed > 1 else "clip du jour"
    return Decision(True, label, today, owed, now, new_anchor)


# --- YouTube, Instagram, Facebook ----------------------------------------------------
FAILURE_PAUSE_AFTER = 3        # échecs consécutifs sur la même vidéo avant une pause
FAILURE_PAUSE_HOURS = 3


@dataclass(frozen=True)
class SecondaryRules:
    start_hour: int = 13
    end_hour: int = 23
    max_posts_per_day: int = 2
    min_hours_between_posts: float = 2

    @classmethod
    def from_config(cls, cfg) -> "SecondaryRules":
        return cls(
            start_hour=int(cfg["start_hour"]),
            end_hour=int(cfg["allowed_end_hour"]),
            max_posts_per_day=int(cfg["secondary_max_posts_per_day"]),
            min_hours_between_posts=float(cfg["secondary_min_hours_between_posts"]),
        )


def decide_secondary(now: datetime, pending: int, posted_times: list[datetime],
                     rules: SecondaryRules, failures: int = 0,
                     last_failure: datetime | None = None, force: bool = False) -> Decision:
    """Peut-on publier la prochaine vidéo en retard sur une plateforme secondaire ?

    Même fenêtre horaire que TikTok ; au plus `max_posts_per_day` par jour et
    `min_hours_between_posts` heures d'écart : le retard se rattrape à 2 vidéos par
    jour, puis la plateforme suit TikTok (1 par jour).
    """
    window = Rules(start_hour=rules.start_hour, end_hour=rules.end_hour)
    today = publishing_day(now, window)
    if pending <= 0:
        return Decision(False, "à jour", today, 0)
    if force:
        return Decision(True, "--force", today, pending, now)
    if not in_window(now, window):
        return Decision(False, f"hors fenêtre de publication ({rules.start_hour:02d}h00 -> "
                               f"{rules.end_hour:02d}h00)", today, pending, next_window_start(now, window))
    posts_today = sum(1 for t in posted_times if publishing_day(t, window) == today)
    if posts_today >= rules.max_posts_per_day:
        return Decision(False, f"{posts_today} vidéos publiées aujourd'hui (max {rules.max_posts_per_day})",
                        today, pending)
    last = max(posted_times) if posted_times else None
    if last is not None:
        earliest = last + timedelta(hours=rules.min_hours_between_posts)
        if now < earliest:
            nxt = earliest if in_window(earliest, window) else next_window_start(earliest, window)
            return Decision(False, f"délai de {rules.min_hours_between_posts:g} h depuis la dernière vidéo "
                                   f"({last:%H:%M})", today, pending, nxt)
    if failures >= FAILURE_PAUSE_AFTER and last_failure is not None:
        resume = last_failure + timedelta(hours=FAILURE_PAUSE_HOURS)
        if now < resume:
            return Decision(False, f"pause après {failures} échecs consécutifs", today, pending, resume)
    label = f"rattrapage ({pending} vidéos en retard)" if pending > 1 else "vidéo du jour"
    return Decision(True, label, today, pending, now)
