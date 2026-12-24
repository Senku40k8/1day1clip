"""Alimentation et réseau : le PC ne se rendort pas pendant une publication.

Quand Windows réveille le PC pour la tâche planifiée, il le rendort au bout de
~2 minutes sans activité. `keep_awake()` le maintient éveillé pendant l'exécution
(sans allumer l'écran), puis rend la main au réglage normal.
"""

from __future__ import annotations

import ctypes
import socket
import sys
import time
from contextlib import contextmanager
from datetime import date, datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


@contextmanager
def keep_awake():
    kernel32 = getattr(getattr(ctypes, "windll", None), "kernel32", None)
    if kernel32 is not None:
        kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    try:
        yield
    finally:
        if kernel32 is not None:
            kernel32.SetThreadExecutionState(ES_CONTINUOUS)


def network_up(host: str = "medal.tv", port: int = 443, timeout: float = 5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_for_network(max_seconds: float, log=None) -> bool:
    """Attend que le réseau réponde (Wi-Fi qui se reconnecte au réveil du PC)."""
    deadline = time.monotonic() + max(0.0, max_seconds)
    announced = False
    while True:
        if network_up():
            if announced and log:
                log.info("Réseau disponible.")
            return True
        if time.monotonic() >= deadline:
            return False
        if not announced and log:
            log.info("Réseau indisponible (réveil du PC ?) : attente jusqu'à %d s...", max_seconds)
            announced = True
        time.sleep(5)


# --- réveil du PC (tâche planifiée « WakeToRun ») ---------------------------------------
def wake_times(cfg) -> list[tuple[int, int]]:
    """Heures de réveil (heure, minute) dans le fuseau de config.json.

    - start_hour + 1 min : la publication du jour (13h01 à Paris) ;
    - start_hour + écart des autres plateformes + 45 min (15h45) : la 2e vidéo du
      rattrapage YouTube/Instagram/Facebook, même si personne n'utilise le PC.
    """
    start = int(cfg["start_hour"])
    end = int(cfg["allowed_end_hour"])
    times = [(start, 1)]
    if any(p != "tiktok" for p in cfg["platforms"]):
        minutes = start * 60 + int(round(float(cfg["secondary_min_hours_between_posts"]) * 60)) + 45
        if 0 < minutes < end * 60 and minutes // 60 != start:
            times.append((minutes // 60, minutes % 60))
    return times


def wake_plan(cfg, today: date | None = None, max_triggers: int = 40, years: int = 4,
              local_tz=None) -> list[tuple[datetime, datetime]]:
    """Déclencheurs quotidiens (début, fin) à l'heure du PC qui tombent aux heures de `wake_times`.

    L'écart entre le fuseau de config.json et celui du PC change avec l'heure d'été (Québec :
    6 h, ou 5 h quelques semaines par an) : une période = des jours consécutifs où l'heure
    locale du réveil est la même. Limité à `max_triggers` (le Planificateur en accepte 48).
    """
    tz = ZoneInfo(cfg["timezone"]) if cfg["timezone"] else None
    today = today or datetime.now(tz).date()
    horizon = today + timedelta(days=366 * years)
    plans: list[list[tuple[datetime, datetime]]] = []
    for hour, minute in wake_times(cfg):
        periods: list[tuple[datetime, datetime]] = []
        day = today
        while day <= horizon:
            moment = datetime.combine(day, dtime(hour, minute), tzinfo=tz)
            if tz is None:
                moment = moment.astimezone()
            local = moment.astimezone(local_tz).replace(tzinfo=None)
            if periods and local - periods[-1][1] == timedelta(days=1):
                periods[-1] = (periods[-1][0], local)
            else:
                periods.append((local, local))
            day += timedelta(days=1)
        plans.append(periods)
    # On garde les périodes les plus proches en premier, toutes heures confondues.
    merged = sorted((p for periods in plans for p in periods), key=lambda p: p[0])
    return merged[:max_triggers]


def _print_wake_plan() -> None:
    from .config import load_config
    cfg = load_config()
    for start, end in wake_plan(cfg):
        # fin = dernier déclenchement + 30 min (le jour de fin est inclus)
        print(f"{start:%Y-%m-%dT%H:%M:%S}|{end + timedelta(minutes=30):%Y-%m-%dT%H:%M:%S}")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--wake-plan":
        _print_wake_plan()
