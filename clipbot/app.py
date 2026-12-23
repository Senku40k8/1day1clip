"""Orchestration : règles -> anti-lag -> choix du clip -> montage -> TikTok -> état."""

from __future__ import annotations

import argparse
import msvcrt
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path

from . import policy
from .clips import Clip, Compilation, Segment, build_queue, pending
from .config import PROJECT_ROOT, load_config
from .guard import GAME_DETECTED_MESSAGE, GameGuard, GameRunning, game_running, lower_own_priority
from .logs import setup_logging
from .medal_local import MedalLibrary
from .medal_online import ClipUnavailable, MedalOnline, MedalUnreachable
from .state import State, now_local, set_timezone

EXIT_OK, EXIT_ERROR, EXIT_LOGIN = 0, 1, 2
MAX_SKIPS_PER_RUN = 5


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="main.py", description="1 day 1 clip : Medal.tv -> TikTok, un clip par jour.")
    p.add_argument("--login", action="store_true", help="ouvre le navigateur pour se connecter à TikTok (une fois)")
    p.add_argument("--dry-run", action="store_true",
                   help="choisit et monte le prochain clip sans rien publier ni modifier state.json")
    p.add_argument("--force", action="store_true",
                   help="ignore fenêtre horaire, quota et délai (la protection Valorant reste active)")
    p.add_argument("--no-publish", action="store_true",
                   help="va jusqu'à la page TikTok remplie mais ne clique pas sur Publier")
    p.add_argument("--ignore-game", action="store_true",
                   help="publie même si Valorant est ouvert (lancement manuel)")
    p.add_argument("--status", action="store_true", help="affiche l'état, la décision et les prochains clips")
    p.add_argument("--config", help="chemin d'un autre fichier de configuration")
    p.add_argument("-v", "--verbose", action="store_true", help="logs détaillés dans la console")
    return p.parse_args(argv)


@contextmanager
def single_instance(lock_path: Path):
    """Empêche deux exécutions simultanées (tâche horaire + lancement manuel)."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(lock_path, "a+")
    try:
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        fh.close()
        yield False
        return
    try:
        yield True
    finally:
        try:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        fh.close()


class App:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.cfg = load_config(args.config)
        self.log = setup_logging(self.cfg.path_of("logs_dir"), args.verbose)
        set_timezone(self.cfg["timezone"])
        self.rules = policy.Rules.from_config(self.cfg)
        self.state = State.load(self.cfg.path_of("state_file"), int(self.cfg["first_clip_number"]))
        self.temp_dir = self.cfg.path_of("temp_dir")
        self.output_dir = self.cfg.path_of("output_dir")

    # --- utilitaires ---------------------------------------------------------
    def event(self, level: str, message: str, persist: bool = True) -> None:
        getattr(self.log, level.lower())(message)
        if persist and not self.args.dry_run:
            self.state.log_event(level.upper(), message)
            self.state.save()

    def caption(self, number: int) -> str:
        return self.cfg["caption_template"].format(n=number)

    def collect_queue(self) -> tuple[list[Clip], str | None]:
        online = MedalOnline(self.cfg)
        user_id = online.resolve_user_id(self.cfg["medal_profile_url"])
        clips, detected = MedalLibrary(self.cfg, self.temp_dir).collect(user_id)
        if not self.cfg["online_enabled"]:
            clips = [c for c in clips if c.source == "local"]
        queue = build_queue(clips, prefer_edits=bool(self.cfg["prefer_edits"]))
        todo = pending(queue, self.state.known_keys(), self.state.last_published_recorded_at(),
                       bool(self.cfg["strict_order"]))
        return todo, user_id or detected

    # --- commandes -------------------------------------------------------------
    def login(self) -> int:
        from .tiktok import TikTokUploader
        ok = TikTokUploader(self.cfg, self.cfg.path_of("browser_profile_dir"), self.cfg.path_of("logs_dir")).login()
        self.log.info("Connexion TikTok %s.", "enregistrée" if ok else "NON détectée")
        return EXIT_OK if ok else EXIT_LOGIN

    def status(self) -> int:
        now = now_local()
        d = policy.decide(now, self.state, self.rules)
        print(f"Heure ({self.cfg['timezone'] or 'PC'}) : {now:%d/%m %H:%M}  "
              f"(fenêtre {self.rules.start_hour:02d}h -> {self.rules.end_hour:02d}h)")
        print(f"Prochain clip      : #{self.state.clip_number}")
        print(f"Dernier post       : {self.state.data['last_post_at'] or 'jamais'}")
        print(f"Jour de publication: {d.day}  (clips dus : {max(d.owed, 0)})")
        print(f"Décision maintenant: {'PUBLIER' if d.allowed else 'attendre'} - {d.reason}")
        if d.next_eligible and not d.allowed:
            print(f"Prochaine possibilité : {d.next_eligible:%d/%m %H:%M}")
        games = game_running(self.cfg)
        print(f"Valorant           : {'EN COURS (' + ', '.join(games) + ')' if games else 'fermé'}")
        todo, uid = self.collect_queue()
        print(f"Compte Medal       : {uid or 'inconnu'}")
        print(f"Clips en attente   : {len(todo)}")
        min_s = float(self.cfg["min_video_seconds"])
        if min_s > 0:
            print(f"  (un clip de moins de {min_s:g} s est enchaîné avec les suivants dans la même vidéo)")
        for clip in todo[:10]:
            print(f"  - {clip.label}")
        unconfirmed = [p for p in self.state.data["published"] if not p.get("confirmed")]
        if unconfirmed:
            print(f"/!\\ {len(unconfirmed)} publication(s) non confirmée(s), à vérifier sur TikTok :",
                  ", ".join(f"#{p['number']}" for p in unconfirmed))
        return EXIT_OK

    def run(self) -> int:
        args = self.args
        now = now_local()

        # 1) Règles (lecture d'un petit JSON) : sortie immédiate si rien à faire.
        decision = policy.decide(now, self.state, self.rules, force=args.force)
        if not decision.allowed:
            msg = f"Rien à publier : {decision.reason}."
            if decision.next_eligible:
                msg += f" Prochaine possibilité : {decision.next_eligible:%d/%m %H:%M}."
            self.log.info(msg)
            return EXIT_OK

        # 2) Anti-lag : Valorant ouvert -> on ne lance rien.
        games = game_running(self.cfg)
        if games and not args.ignore_game:
            self.event("WARNING", f"{GAME_DETECTED_MESSAGE} ({', '.join(games)})")
            return EXIT_OK
        if games:
            self.log.info("--ignore-game : Valorant ouvert (%s), traitement en arrière-plan.", ", ".join(games))
        lower_own_priority()
        guard = GameGuard(self.cfg, enabled=False if args.ignore_game else None)
        self.log.info("Publication autorisée : %s.", decision.reason)

        # 3) File d'attente
        todo, user_id = self.collect_queue()
        if not todo:
            self.event("WARNING", "File d'attente vide : aucun nouveau clip Valorant à publier.")
            return EXIT_OK

        number = self.state.clip_number
        caption = self.caption(number)
        try:
            comp = self._gather(todo, guard, user_id)
            if comp is None:
                return EXIT_OK
            return self._process(comp, number, caption, decision, guard)
        except GameRunning as exc:
            self.event("WARNING", f"{GAME_DETECTED_MESSAGE} (pendant le traitement : {exc})")
            return EXIT_OK
        except MedalUnreachable as exc:
            self.event("ERROR", f"Medal.tv injoignable ({exc}) : nouvel essai à la prochaine exécution.")
            return EXIT_ERROR

    # --- choix des clips ---------------------------------------------------------
    def _fetch(self, clip: Clip, guard, user_id) -> Segment:
        """Rend le clip disponible sur le disque (téléchargement si besoin) et mesure sa durée."""
        from .video import RenderError, find_ffmpeg, probe
        local_ok = clip.path is not None and clip.path.exists()
        downloaded = not local_ok
        if local_ok:
            path = clip.path
        elif not clip.remote_id:
            raise ClipUnavailable("fichier introuvable sur le disque")
        else:
            path = self.temp_dir / "downloads" / f"{clip.remote_id}.mp4"
            if not path.exists():
                MedalOnline(self.cfg).download(clip.remote_id, path, guard, user_id)
        try:
            info = probe(find_ffmpeg(self.cfg["ffmpeg_path"]), path)
        except RenderError as exc:
            if downloaded:
                path.unlink(missing_ok=True)
            raise ClipUnavailable(f"vidéo illisible : {exc}") from exc
        if info.duration <= 0:
            raise ClipUnavailable("durée de la vidéo illisible")
        if info.duration < float(self.cfg["min_clip_seconds"]):
            raise ClipUnavailable(f"vidéo de {info.duration:.1f} s seulement (capture d'écran ?)")
        return Segment(clip=clip, path=path, duration=info.duration, info=info, downloaded=downloaded)

    def _gather(self, todo: list[Clip], guard, user_id) -> Compilation | None:
        """Prend le prochain clip ; s'il est trop court, enchaîne les suivants (ordre
        chronologique) jusqu'à `min_video_seconds`. Chaque clip n'est utilisé qu'une fois."""
        min_s = float(self.cfg["min_video_seconds"])
        comp = Compilation(min_s)
        skips = 0
        for clip in todo:
            if comp.complete or skips >= MAX_SKIPS_PER_RUN:
                break
            if comp.overlaps(clip):
                continue
            try:
                segment = self._fetch(clip, guard, user_id)
            except ClipUnavailable as exc:
                skips += 1
                self.event("WARNING", f"Clip ignoré ({clip.label}) : {exc}")
                if not self.args.dry_run:
                    self.state.record_skip(clip, str(exc))
                    self.state.save()
                continue
            comp.add(segment)
            if not comp.complete:
                self.log.info("Clip court (%.1f s) : %s -> ajout du clip suivant (%.1f s / %g s).",
                              segment.duration, clip.label, comp.total, min_s)

        if not comp.segments:
            self.event("WARNING", "Aucun clip publiable trouvé pour cette exécution.")
            return None
        if not comp.complete:
            if skips >= MAX_SKIPS_PER_RUN:
                self.event("WARNING", "Trop de clips indisponibles : nouvel essai à la prochaine exécution.")
            else:
                self.event("WARNING", f"Pas assez de clips pour atteindre {min_s:g} s "
                                      f"({len(comp.segments)} clip(s), {comp.total:.1f} s) : "
                                      "en attente de nouveaux clips Valorant.")
            return None
        return comp

    def _process(self, comp: Compilation, number: int, caption: str, decision, guard) -> int:
        from .video import render
        args = self.args
        self.log.info("Vidéo #%d : %s", number, comp.label)

        guard.check(force_now=True)
        rendered = self.output_dir / f"clip_{number:04d}.mp4"
        from .music import pick_track
        render([(s.path, s.info) for s in comp.segments], rendered, self.cfg, guard,
               int(self.cfg["audio_track"]), music=pick_track(self.cfg, self.temp_dir, number))

        if args.dry_run:
            self.log.info("--dry-run : vidéo prête dans %s (rien n'est publié).", rendered)
            self.log.info("Légende : %s", caption)
            return EXIT_OK

        from .tiktok import NotLoggedIn, TikTokUploader
        uploader = TikTokUploader(self.cfg, self.cfg.path_of("browser_profile_dir"),
                                  self.cfg.path_of("logs_dir"), guard)
        try:
            result = uploader.publish(rendered, caption, submit=not args.no_publish)
        except NotLoggedIn as exc:
            self.event("ERROR", f"TikTok : {exc}")
            return EXIT_LOGIN
        except GameRunning:
            raise
        except Exception as exc:
            self.event("ERROR", f"Échec de la publication TikTok : {exc}")
            return EXIT_ERROR

        if not result.posted:  # --no-publish
            return EXIT_OK

        # Clic sur Publier effectué : on enregistre même sans confirmation visible,
        # pour ne jamais republier le même clip (anti-spam). À vérifier dans ce cas.
        self.state.record_publish(comp.segments, now_local(), decision.day, result.confirmed,
                                  decision.new_anchor, caption)
        if result.confirmed:
            self.event("INFO", f"Clip #{number} publié : {comp.label}")
        else:
            self.event("WARNING", f"Clip #{number} envoyé mais confirmation TikTok non détectée : "
                                  f"vérifie ton profil (capture : {result.screenshot}).")
        self.state.save()
        rendered.unlink(missing_ok=True)
        for segment in comp.segments:
            if segment.downloaded:
                segment.path.unlink(missing_ok=True)
        return EXIT_OK


def main(argv=None) -> int:
    args = parse_args(argv)
    app = App(args)
    if args.login:
        return app.login()
    if args.status:
        return app.status()
    with single_instance(PROJECT_ROOT / "temp" / ".lock") as acquired:
        if not acquired:
            app.log.info("Une autre exécution est déjà en cours : sortie.")
            return EXIT_OK
        try:
            return app.run()
        except Exception as exc:  # dernier filet : tout est journalisé
            app.log.exception("Erreur inattendue : %s", exc)
            if not args.dry_run:
                app.state.log_event("ERROR", f"Erreur inattendue : {exc}")
                app.state.save()
            return EXIT_ERROR
        finally:
            shutil.rmtree(app.temp_dir / "medal_db", ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
