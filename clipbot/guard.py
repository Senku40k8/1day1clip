"""Protection anti-lag : détection de Valorant et priorité basse pour tout le reste.

- `game_running()` est appelé au démarrage : si Valorant tourne, on s'arrête
  avant tout téléchargement, FFmpeg ou navigateur.
- `GameGuard.check()` est rappelé pendant les étapes longues (téléchargement,
  encodage, upload) : si tu lances une partie entre-temps, tout est interrompu.
"""

from __future__ import annotations

import time

import psutil

GAME_DETECTED_MESSAGE = "Valorant détecté en cours d'exécution - report d'1 heure"


class GameRunning(Exception):
    """Levée quand Valorant démarre pendant un traitement."""


def game_running(cfg) -> list[str]:
    """Renvoie les processus « en jeu » trouvés (liste vide si aucun)."""
    game_names = {n.lower() for n in cfg["game_processes"]}
    riot = (cfg["riot_client_process"] or "").lower()
    found: list[str] = []
    for proc in psutil.process_iter(["name"]):
        name = (proc.info.get("name") or "").lower()
        if name in game_names:
            found.append(proc.info["name"])
        elif riot and name == riot:
            # Le client Riot reste souvent ouvert dans la barre des tâches sans jouer.
            # Il ne bloque que s'il lance Valorant (ou si l'option stricte est active).
            if cfg["riot_client_always_blocks"]:
                found.append(proc.info["name"])
                continue
            try:
                cmdline = " ".join(proc.cmdline()).lower()
            except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
                continue
            if "--launch-product=valorant" in cmdline:
                found.append(proc.info["name"] + " (lancement de Valorant)")
    return sorted(set(found))


class GameGuard:
    """Vérification pendant le traitement, limitée à une fois toutes les `interval` secondes.

    Désactivée par défaut (`stop_if_game_starts: false`) : Valorant n'est vérifié qu'au
    démarrage, et un traitement déjà lancé va jusqu'à la publication en arrière-plan
    (priorité basse) même si une partie commence.
    """

    def __init__(self, cfg, interval: float = 5.0, enabled: bool | None = None):
        self.cfg = cfg
        self.interval = interval
        self.enabled = bool(cfg["stop_if_game_starts"]) if enabled is None else enabled
        self._last = 0.0

    def check(self, force_now: bool = False) -> None:
        if not self.enabled:
            return
        now = time.monotonic()
        if not force_now and now - self._last < self.interval:
            return
        self._last = now
        found = game_running(self.cfg)
        if found:
            raise GameRunning(", ".join(found))


def lower_own_priority() -> None:
    """Passe le script en priorité « inférieure à la normale ».

    Sous Windows, les processus enfants (FFmpeg, navigateur) héritent de cette classe.
    """
    try:
        psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
    except (AttributeError, psutil.Error, OSError):
        pass
