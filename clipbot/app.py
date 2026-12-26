"""Orchestration : règles -> anti-lag -> choix du clip -> montage -> publications -> état.

TikTok publie le clip du jour (numéro suivant). YouTube, Instagram et Facebook
reprennent ensuite les mêmes vidéos, avec le même numéro, et rattrapent leur
retard à 2 vidéos par jour au plus.
"""

from __future__ import annotations

import argparse
import json
import msvcrt
import re
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path

from . import captions, policy
from .browser import SITES, BrowserSession, NotLoggedIn, PublishResult, WrongAccount
from .clips import Clip, Compilation, Segment, build_queue, pending
from .config import PLATFORMS, PROJECT_ROOT, load_config
from .guard import GAME_DETECTED_MESSAGE, GameGuard, GameRunning, game_running, lower_own_priority
from .logs import setup_logging
from .medal_local import MedalLibrary
from .medal_online import ClipUnavailable, MedalOnline, MedalUnreachable
from .state import State, now_local, set_timezone

EXIT_OK, EXIT_ERROR, EXIT_LOGIN = 0, 1, 2
MAX_SKIPS_PER_RUN = 5
RENDER_VERSION = 6          # à incrémenter quand le rendu change (invalide le cache)
LABELS = {p: SITES[p]["name"] for p in PLATFORMS}


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="main.py",
                                description="1 day 1 clip : Medal.tv -> TikTok, YouTube, Instagram, Facebook.")
    p.add_argument("--login", nargs="*", metavar="PLATEFORME",
                   help="ouvre le navigateur pour te connecter (toutes les plateformes, ou celles indiquées : "
                        "tiktok youtube instagram facebook)")
    p.add_argument("--dry-run", action="store_true",
                   help="choisit et monte les prochaines vidéos sans rien publier ni modifier state.json")
    p.add_argument("--force", action="store_true",
                   help="ignore fenêtre horaire, quota et délai (la protection Valorant reste active)")
    p.add_argument("--no-publish", action="store_true",
                   help="remplit les formulaires de publication mais ne clique pas sur Publier")
    p.add_argument("--ignore-game", action="store_true",
                   help="publie même si Valorant est ouvert (lancement manuel)")
    p.add_argument("--platforms", nargs="+", metavar="PLATEFORME",
                   help="limite cette exécution à ces plateformes")
    p.add_argument("--preview", nargs="?", type=int, const=3, metavar="N",
                   help="monte les N prochaines vidéos (3 par défaut) dans output/ pour les regarder avant publication")
    p.add_argument("--skip", nargs="+", metavar="CLIP",
                   help="ne jamais publier ces clips (ID Medal, lien Medal ou nom de fichier) : ajoutés à blacklist.txt")
    p.add_argument("--status", action="store_true", help="affiche l'état, les décisions et les prochains clips")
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


def blacklist_entry(raw: str) -> str | None:
    """« https://medal.tv/games/valorant/clips/abc123?x » -> « abc123 » ; clés et noms en minuscules."""
    text = raw.strip()
    if not text or text.startswith("#"):
        return None
    if "medal.tv" in text:
        text = re.sub(r"[?#].*$", "", text).rstrip("/")
        # lien de partage : .../clips/<ID>/d1337xxxx -> l'ID est juste après /clips/
        m = re.search(r"/clips?/([^/]+)", text)
        text = m.group(1) if m else text.rsplit("/", 1)[-1]
    for prefix in ("medal:", "local:", "file:"):
        if text.lower().startswith(prefix):
            text = text[len(prefix):]
    return text.lower() or None


def entry_blacklisted(entry: dict | None, entries: set[str]) -> bool:
    """Une vidéo déjà publiée (entrée de state.json) contient-elle un clip de la liste noire ?"""
    if not entry or not entries:
        return False
    names: set[str] = set()
    clips = entry.get("clips") or []
    for key in list(entry.get("keys") or []) + [c.get("key") for c in clips]:
        if key:
            names.add(key.lower())
            if ":" in key:
                names.add(key.split(":", 1)[1].lower())
    for c in clips:
        if c.get("medal_id"):
            names.add(str(c["medal_id"]).lower())
        if c.get("path"):
            path = Path(c["path"])
            names |= {path.name.lower(), path.stem.lower()}
    return bool(names & entries)


class App:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.cfg = load_config(args.config)
        self.log = setup_logging(self.cfg.path_of("logs_dir"), args.verbose)
        set_timezone(self.cfg["timezone"])
        self.rules = policy.Rules.from_config(self.cfg)
        self.srules = policy.SecondaryRules.from_config(self.cfg)
        self.state = State.load(self.cfg.path_of("state_file"), int(self.cfg["first_clip_number"]))
        self.temp_dir = self.cfg.path_of("temp_dir")
        self.output_dir = self.cfg.path_of("output_dir")
        self.notes: list[tuple[str, str]] = []      # (niveau, texte) pour la notification de fin
        self._titles: dict[str, str] | None = None
        self._user_id: str | None = None
        platforms = list(self.cfg["platforms"])
        if args.platforms:
            wanted = [p.lower() for p in args.platforms]
            unknown = [p for p in wanted if p not in PLATFORMS]
            if unknown:
                raise SystemExit(f"Plateforme inconnue : {', '.join(unknown)} (choix : {', '.join(PLATFORMS)})")
            platforms = [p for p in platforms if p in wanted]
        self.platforms = platforms

    # --- utilitaires ---------------------------------------------------------
    @property
    def readonly(self) -> bool:
        return bool(self.args.dry_run or self.args.preview is not None)

    @property
    def test_run(self) -> bool:
        """Essai manuel (rien n'est publié) : ni compteur d'échecs ni notification."""
        return bool(self.readonly or self.args.no_publish)

    def event(self, level: str, message: str, persist: bool = True) -> None:
        getattr(self.log, level.lower())(message)
        if persist and not self.readonly:
            self.state.log_event(level.upper(), message)
            self.state.save()

    def note(self, level: str, text: str) -> None:
        self.notes.append((level, text))

    def tags(self, platform: str) -> list[str]:
        return list(self.cfg["hashtags"].get(platform, []))

    def caption(self, platform: str, number: int, title: str | None) -> str:
        return captions.caption(number, title, self.tags(platform), int(self.cfg["caption_blank_lines"]))

    def blacklist(self) -> set[str]:
        path = self.cfg.path_of("blacklist_file")
        if not path.exists():
            return set()
        entries = (blacklist_entry(line) for line in path.read_text(encoding="utf-8").splitlines())
        return {e for e in entries if e}

    def collect_queue(self) -> tuple[list[Clip], str | None]:
        online = MedalOnline(self.cfg)
        user_id = online.resolve_user_id(self.cfg["medal_profile_url"])
        clips, detected = MedalLibrary(self.cfg, self.temp_dir).collect(user_id)
        self._titles = {k: c.title for c in clips if c.title for k in c.keys}
        if not self.cfg["online_enabled"]:
            clips = [c for c in clips if c.source == "local"]
        queue = build_queue(clips, prefer_edits=bool(self.cfg["prefer_edits"]))
        todo = pending(queue, self.state.known_keys(), self.state.last_published_recorded_at(),
                       bool(self.cfg["strict_order"]), self.blacklist())
        self._user_id = user_id or detected
        return todo, self._user_id

    def secondary_decision(self, platform: str, now=None) -> policy.Decision:
        now = now or now_local()
        count, last_failure, _ = self.state.failure(platform)
        return policy.decide_secondary(now, len(self.state.platform_pending(platform)),
                                       self.state.platform_posted_times(platform), self.srules,
                                       count, last_failure, force=self.args.force)

    # --- commandes -------------------------------------------------------------
    def login(self) -> int:
        from .browser import login
        wanted = [p.lower() for p in self.args.login] or list(self.cfg["platforms"])
        unknown = [p for p in wanted if p not in SITES]
        if unknown:
            self.log.error("Plateforme inconnue : %s (choix : %s).", ", ".join(unknown), ", ".join(SITES))
            return EXIT_ERROR
        status = login(self.cfg, self.cfg.path_of("browser_profile_dir"), wanted)
        return EXIT_OK if all(status.values()) else EXIT_LOGIN

    def skip(self) -> int:
        path = self.cfg.path_of("blacklist_file")
        current = self.blacklist()
        added = []
        for raw in self.args.skip:
            entry = blacklist_entry(raw)
            if entry and entry not in current:
                added.append(entry)
                current.add(entry)
        if added:
            existed = path.exists()
            with path.open("a", encoding="utf-8") as fh:
                if not existed:
                    fh.write("# Clips à ne jamais publier : un ID Medal (ou lien Medal, ou nom de fichier) par ligne.\n")
                for entry in added:
                    fh.write(entry + "\n")
        print(f"Liste noire ({path.name}) : {len(added)} ajout(s), {len(current)} clip(s) au total.")
        for entry in added:
            print(f"  + {entry}")
        return EXIT_OK

    def status(self) -> int:
        now = now_local()
        print(f"Heure ({self.cfg['timezone'] or 'PC'}) : {now:%d/%m %H:%M}  "
              f"(fenêtre {self.rules.start_hour:02d}h -> {self.rules.end_hour:02d}h)")
        if "tiktok" in self.platforms:
            d = policy.decide(now, self.state, self.rules)
            print(f"TikTok    : prochain clip #{self.state.clip_number} - "
                  f"{'PUBLIER' if d.allowed else 'attendre'} ({d.reason})"
                  + (f", prochaine possibilité {d.next_eligible:%d/%m %H:%M}" if d.next_eligible and not d.allowed
                     else ""))
        for p in self.platforms:
            if p == "tiktok":
                continue
            d = self.secondary_decision(p, now)
            todo = self.state.platform_pending(p)
            last = self.state.platform_last_post_at(p)
            line = f"{LABELS[p]:<10}: {len(todo)} vidéo(s) en retard"
            if todo:
                line += f" (prochaine #{todo[0]})"
            if last:
                line += f", dernière publication {last:%d/%m %H:%M}"
            line += f" - {'PUBLIER' if d.allowed else 'attendre'} ({d.reason})"
            if d.next_eligible and not d.allowed:
                line += f", prochaine possibilité {d.next_eligible:%d/%m %H:%M}"
            print(line)
            count, _, error = self.state.failure(p)
            if count:
                print(f"            {count} échec(s) consécutif(s) : {error[:150]}")
        games = game_running(self.cfg)
        print(f"Valorant  : {'EN COURS (' + ', '.join(games) + ')' if games else 'fermé'}")
        todo, uid = self.collect_queue()
        print(f"Compte Medal : {uid or 'inconnu'} - {len(todo)} clip(s) en attente"
              f" ({len(self.blacklist())} dans la liste noire)")
        for clip in todo[:10]:
            title = captions.clean_title(clip.title)
            print(f"  - {clip.label}" + (f" « {title} »" if title else ""))
        unconfirmed = {"tiktok": [p for p in self.state.data["published"] if not p.get("confirmed")]}
        for p in PLATFORMS:
            if p != "tiktok":
                unconfirmed[p] = [e for e in self.state.platform(p)["posted"] if not e.get("confirmed")]
        for p, entries in unconfirmed.items():
            if entries:
                print(f"/!\\ {len(entries)} publication(s) {LABELS[p]} non confirmée(s), à vérifier :",
                      ", ".join(f"#{e['number']}" for e in entries))
        return EXIT_OK

    def preview(self) -> int:
        """Monte les prochaines vidéos TikTok pour les regarder avant publication."""
        count = max(1, int(self.args.preview))
        guard = GameGuard(self.cfg, enabled=False)
        lower_own_priority()
        todo, user_id = self.collect_queue()
        used: set[str] = set()
        number = self.state.clip_number
        made = []
        for k in range(count):
            remaining = [c for c in todo if not (c.keys & used)]
            comp = self._gather(remaining, guard, user_id)
            if comp is None:
                break
            used |= comp.keys
            title = comp.title()
            video = self._render_comp(comp, number + k, guard, title)
            self._delete_downloads(comp.segments)
            made.append((number + k, video, comp, title))
        print()
        for n, video, comp, title in made:
            print(f"#{n} : {video}")
            print(f"     accroche : {title or '(aucune : titre Medal générique)'}")
            for s in comp.segments:
                print(f"     - {s.clip.label}  [--skip {s.clip.remote_id or (s.clip.path.name if s.clip.path else s.clip.key)}]")
        if made:
            print("\nUn clip ne te plaît pas ? python main.py --skip <ID> (la vidéo suivante prendra sa place).")
        return EXIT_OK

    # --- exécution normale -------------------------------------------------------
    def run(self) -> int:
        args = self.args
        now = now_local()
        tiktok = policy.decide(now, self.state, self.rules, force=args.force) if "tiktok" in self.platforms else None
        secondary = {p: self.secondary_decision(p, now) for p in self.platforms if p != "tiktok"}
        if not (tiktok and tiktok.allowed) and not any(d.allowed for d in secondary.values()):
            reasons = []
            if tiktok:
                reasons.append(f"TikTok : {tiktok.reason}" + (
                    f" (prochaine possibilité {tiktok.next_eligible:%d/%m %H:%M})" if tiktok.next_eligible else ""))
            reasons += [f"{LABELS[p]} : {d.reason}" for p, d in secondary.items()]
            self.log.info("Rien à publier. %s.", " ; ".join(reasons))
            return EXIT_OK

        # Anti-lag : Valorant ouvert -> on ne lance rien.
        games = game_running(self.cfg)
        if games and not args.ignore_game:
            self.event("WARNING", f"{GAME_DETECTED_MESSAGE} ({', '.join(games)})")
            return EXIT_OK
        if games:
            self.log.info("--ignore-game : Valorant ouvert (%s), traitement en arrière-plan.", ", ".join(games))
        lower_own_priority()
        guard = GameGuard(self.cfg, enabled=False if args.ignore_game else None)

        from .power import keep_awake, wait_for_network
        with keep_awake():
            if not wait_for_network(float(self.cfg["wait_network_seconds"]), self.log):
                self.event("WARNING", "Pas de connexion Internet : nouvel essai à la prochaine exécution.")
                return EXIT_ERROR
            code = EXIT_OK
            with BrowserSession(self.cfg, self.cfg.path_of("browser_profile_dir")) as session:
                try:
                    if tiktok and tiktok.allowed:
                        self.log.info("TikTok : publication autorisée (%s).", tiktok.reason)
                        code = max(code, self._run_tiktok(tiktok, guard, session))
                    for platform in secondary:
                        decision = self.secondary_decision(platform)   # TikTok vient peut-être de publier
                        if decision.allowed:
                            self.log.info("%s : publication autorisée (%s).", LABELS[platform], decision.reason)
                            code = max(code, self._run_secondary(platform, guard, session))
                except GameRunning as exc:
                    self.event("WARNING", f"{GAME_DETECTED_MESSAGE} (pendant le traitement : {exc})")
                except MedalUnreachable as exc:
                    self.event("ERROR", f"Medal.tv injoignable ({exc}) : nouvel essai à la prochaine exécution.")
                    code = max(code, EXIT_ERROR)
        if not self.readonly:
            self._cleanup_renders()
        self._notify()
        return code

    # --- TikTok -------------------------------------------------------------------------
    def _run_tiktok(self, decision, guard, session) -> int:
        todo, user_id = self.collect_queue()
        if not todo:
            day = decision.day.isoformat()
            first = self.state.data.get("queue_empty_day") != day
            # signalé une fois par jour (la tâche réessaie toutes les heures)
            self.event("WARNING", "File d'attente vide : aucun nouveau clip Valorant à publier.", persist=first)
            if first and not self.test_run:
                self.note("warning", "TikTok : plus aucun clip Valorant en attente dans Medal.")
                self.state.data["queue_empty_day"] = day
                self.state.save()
            return EXIT_OK
        number = self.state.clip_number
        comp = self._gather(todo, guard, user_id)
        if comp is None:
            return EXIT_OK
        title = comp.title()
        self.log.info("Vidéo #%d : %s", number, comp.label)
        from .video import RenderError
        try:
            video = self._render_comp(comp, number, guard, title)
        except (RenderError, OSError) as exc:
            self._delete_downloads(comp.segments)
            ids = " ".join(s.clip.remote_id or (s.clip.path.name if s.clip.path else s.clip.key)
                           for s in comp.segments)
            return self._failure("tiktok", number, f"Montage de la vidéo #{number} impossible ({exc}). "
                                                   f"Pour écarter ce clip : python main.py --skip {ids}")
        caption = self.caption("tiktok", number, title)
        if self.args.dry_run:
            self.log.info("--dry-run : vidéo #%d prête dans %s (rien n'est publié).", number, video)
            self.log.info("Légende TikTok : %s", caption.split("\n")[0])
            return EXIT_OK

        from .tiktok import TikTokUploader
        uploader = TikTokUploader(self.cfg, self.cfg.path_of("logs_dir"), guard)
        result = self._publish("tiktok", number, lambda page: uploader.publish(
            page, video, caption, number, submit=not self.args.no_publish), session)
        if isinstance(result, int):
            return result
        if not result.posted:  # --no-publish
            return EXIT_OK
        # Clic sur Publier effectué : on enregistre même sans confirmation visible,
        # pour ne jamais republier le même clip (anti-spam). À vérifier dans ce cas.
        self.state.record_publish(comp.segments, now_local(), decision.day, result.confirmed,
                                  decision.new_anchor, caption, title)
        self.state.clear_failure("tiktok")
        if result.confirmed:
            self.event("INFO", f"Clip #{number} publié sur TikTok : {comp.label}")
            self.note("success", f"#{number} publié sur TikTok" + (f" – {title}" if title else ""))
        else:
            self.event("WARNING", f"Clip #{number} envoyé sur TikTok mais confirmation non détectée : "
                                  f"vérifie ton profil (capture : {result.screenshot}).")
            self.note("warning", f"#{number} envoyé sur TikTok, confirmation à vérifier")
        self.state.save()
        self._delete_downloads(comp.segments)
        return EXIT_OK

    # --- YouTube / Instagram / Facebook ---------------------------------------------------
    def _run_secondary(self, platform: str, guard, session) -> int:
        label = LABELS[platform]
        todo = self.state.platform_pending(platform)
        if not todo:
            return EXIT_OK
        pending_submit = self.state.submitting(platform)
        if pending_submit is not None and not self.test_run:
            sub_number, sub_at = pending_submit
            if sub_number in todo:
                # le programme s'est arrêté juste après le clic final : ne jamais republier
                self.state.record_platform_post(platform, sub_number, sub_at or now_local(), False, None)
                self.state.save()
                msg = (f"{label} : vidéo #{sub_number} envoyée lors d'une exécution interrompue, "
                       "comptée comme publiée (vérifie qu'elle est bien en ligne).")
                self.event("WARNING", msg)
                self.note("warning", msg)
                return EXIT_OK
            self.state.clear_submitting(platform)
            self.state.save()
        # --skip vaut aussi pour les vidéos déjà sur TikTok mais pas encore ici
        blacklist = self.blacklist()
        number = entry = None
        for n in todo:
            e = self.state.published_entry(n)
            if blacklist and entry_blacklisted(e, blacklist):
                self.log.info("%s : vidéo #%d dans la liste noire, passée.", label, n)
                if not self.test_run:
                    self.state.record_platform_skip(platform, n, "liste noire (--skip)")
                    self.state.save()
                continue
            number, entry = n, e
            break
        if number is None:
            return EXIT_OK
        from .video import RenderError
        try:
            video, title = self._video_for_entry(entry, guard)
        except ClipUnavailable as exc:
            msg = f"{label} : vidéo #{number} impossible à remonter ({exc}), passée."
            self.event("WARNING", msg)
            self.note("warning", msg)
            if not self.test_run:
                self.state.record_platform_skip(platform, number, str(exc))
                self.state.save()
            return EXIT_OK
        except (RenderError, OSError) as exc:
            return self._failure(platform, number, f"Montage de la vidéo #{number} pour {label} impossible : {exc}")
        submit = not self.args.no_publish
        logs = self.cfg.path_of("logs_dir")

        def on_submit() -> None:
            self.state.mark_submitting(platform, number)
            try:
                self.state.save()
            except Exception:
                self.state.clear_submitting(platform)   # rien n'a été cliqué : pas d'envoi à supposer
                raise

        if platform == "youtube":
            from .youtube import YouTubeUploader
            yt_title = captions.youtube_title(number, title)
            description = captions.youtube_description(number, title, self.tags("youtube"))
            uploader = YouTubeUploader(self.cfg, logs, guard)
            action = lambda page: uploader.publish(page, video, yt_title, description, number,  # noqa: E731
                                                   submit, on_submit)
            summary = yt_title
        else:
            caption = self.caption(platform, number, title)
            if platform == "instagram":
                from .instagram import InstagramUploader
                uploader = InstagramUploader(self.cfg, logs, guard)
            else:
                from .facebook import FacebookUploader
                uploader = FacebookUploader(self.cfg, logs, guard)
            action = lambda page: uploader.publish(page, video, caption, number, submit, on_submit)  # noqa: E731
            summary = caption.split("\n")[0]
        if self.args.dry_run:
            self.log.info("--dry-run : %s, vidéo #%d prête (%s) : %s", LABELS[platform], number, video.name,
                          captions.normalize(summary))
            return EXIT_OK

        result = self._publish(platform, number, action, session)
        if isinstance(result, int):
            return result
        if not result.posted:
            return EXIT_OK
        self.state.record_platform_post(platform, number, now_local(), result.confirmed, result.url)
        self.state.save()
        left = len(self.state.platform_pending(platform))
        late = f" ({left} encore en retard)" if left else ""
        if result.confirmed:
            self.event("INFO", f"Vidéo #{number} publiée sur {LABELS[platform]}{late}.")
            self.note("success", f"#{number} publié sur {LABELS[platform]}" + (f" – {title}" if title else ""))
        else:
            self.event("WARNING", f"Vidéo #{number} envoyée sur {LABELS[platform]} mais confirmation non "
                                  f"détectée{late} : vérifie qu'elle est en ligne"
                                  + (f" (capture : {result.screenshot})" if result.screenshot else "") + ".")
            self.note("warning", f"#{number} envoyé sur {LABELS[platform]}, confirmation à vérifier")
        return EXIT_OK

    def _publish(self, platform: str, number: int, action, session) -> PublishResult | int:
        """Lance une publication dans un onglet ; gère et signale les échecs."""
        label = LABELS[platform]
        page = None
        try:
            page = session.new_page()
            return action(page)
        except GameRunning:
            raise
        except Exception as exc:
            sub = self.state.submitting(platform)
            if sub is not None and sub[0] == number and not self.test_run:
                # erreur APRÈS le clic final : la vidéo est peut-être en ligne, ne jamais la renvoyer
                self.log.warning("%s : erreur après le clic final (%s) : vidéo #%d comptée comme envoyée.",
                                 label, str(exc).split("\n")[0], number)
                return PublishResult(True, False, None, None)
            if isinstance(exc, NotLoggedIn):
                return self._failure(platform, number, f"{label} : {exc}", EXIT_LOGIN)
            if isinstance(exc, WrongAccount):
                return self._failure(platform, number, f"{label} : {exc}")
            return self._failure(platform, number, f"Échec de la publication {label} (#{number}) : {exc}")
        finally:
            if page is not None:
                try:
                    page.close()
                except Exception:
                    pass

    def _failure(self, platform: str, number: int, text: str, code: int = EXIT_ERROR) -> int:
        """Journalise un échec ; compte les échecs consécutifs (pause et notifications limitées)."""
        self.event("ERROR", text)
        if not self.test_run:
            count = self.state.record_failure(platform, number, text)
            self.state.save()
            # une notification au premier échec, puis au moment de la pause (pas toutes les heures)
            if count == 1 or count == policy.FAILURE_PAUSE_AFTER:
                self.note("error", text.split("\n")[0][:220])
        return code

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
            if downloaded:
                path.unlink(missing_ok=True)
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
                if not self.test_run:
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
            self._delete_downloads(comp.segments)
            if skips >= MAX_SKIPS_PER_RUN:
                self.event("WARNING", "Trop de clips indisponibles : nouvel essai à la prochaine exécution.")
            else:
                self.event("WARNING", f"Pas assez de clips pour atteindre {min_s:g} s "
                                      f"({len(comp.segments)} clip(s), {comp.total:.1f} s) : "
                                      "en attente de nouveaux clips Valorant.")
            return None
        return comp

    # --- montage (avec cache) -------------------------------------------------------------
    def _cache_paths(self, number: int) -> tuple[Path, Path]:
        base = self.output_dir / f"video_{number:04d}"
        return base.with_suffix(".mp4"), base.with_suffix(".json")

    def _cache_signature(self, segments: list[Segment], title: str | None) -> dict:
        return {"version": RENDER_VERSION, "title": title,
                "segments": [[s.clip.key, round(s.start, 2), round(s.duration, 2)] for s in segments],
                "layout": self.cfg["video_layout"], "killfeed": bool(self.cfg["killfeed_overlay"]),
                "hook": bool(self.cfg["hook_enabled"]), "music": bool(self.cfg["music_enabled"])}

    def _cached(self, number: int, signature: dict) -> Path | None:
        video, manifest = self._cache_paths(number)
        if not (video.exists() and manifest.exists()):
            return None
        try:
            if json.loads(manifest.read_text(encoding="utf-8")).get("signature") == signature:
                return video
        except (OSError, ValueError):
            pass
        return None

    def _apply_trim(self, segments: list[Segment]) -> None:
        """Vidéo de plus de `max_video_seconds` : on garde le passage le plus intense."""
        from .video import action_start, find_ffmpeg, plan_trim
        plan = plan_trim([s.duration for s in segments], float(self.cfg["max_video_seconds"]))
        if plan is None:
            return
        i, keep = plan
        seg = segments[i]
        track = min(int(self.cfg["audio_track"]), max(seg.info.audio_streams - 1, 0))
        start = action_start(find_ffmpeg(self.cfg["ffmpeg_path"]), seg.path, seg.duration, keep, track) \
            if seg.info.audio_streams else round(seg.duration - keep, 3)
        self.log.info("Vidéo trop longue (%.1f s) : extrait le plus intense gardé, %.1f -> %.1f s de %s.",
                      sum(s.duration for s in segments), start, start + keep, seg.path.name)
        seg.start, seg.duration = start, keep

    def _render_segments(self, segments: list[Segment], number: int, guard, title: str | None,
                         hook: bool = True) -> Path:
        from .music import pick_track
        from .video import Source, render
        signature = self._cache_signature(segments, title)
        signature["hook"] = signature["hook"] and hook
        cached = self._cached(number, signature)
        if cached:
            self.log.info("Vidéo #%d déjà montée : %s", number, cached.name)
            return cached
        video, manifest = self._cache_paths(number)
        manifest.unlink(missing_ok=True)
        sources = []
        for s in segments:
            trimmed = s.start > 0 or s.duration < s.info.duration - 0.05
            sources.append(Source(s.path, s.info, s.start, s.duration if trimmed else None))
        total = sum(src.length for src in sources)
        music = pick_track(self.cfg, self.temp_dir, number, total)
        guard.check(force_now=True)
        render(sources, video, self.cfg, guard, int(self.cfg["audio_track"]),
               music=music[0] if music else None, music_offset=music[1] if music else 0.0,
               hook=title if hook else None, work_dir=self.temp_dir / "render")
        manifest.write_text(json.dumps({"number": number, "signature": signature}, ensure_ascii=False),
                            encoding="utf-8")
        return video

    def _render_robust(self, segments: list[Segment], number: int, guard, title: str | None) -> Path:
        """Montage ; si FFmpeg échoue avec le titre incrusté, nouvel essai sans lui."""
        from .video import RenderError
        try:
            return self._render_segments(segments, number, guard, title)
        except RenderError as exc:
            if not (title and self.cfg["hook_enabled"]):
                raise
            self.log.warning("Montage #%d impossible avec le titre incrusté (%s) : nouvel essai sans titre.",
                             number, str(exc).split("\n")[0][:200])
            return self._render_segments(segments, number, guard, title, hook=False)

    def _render_comp(self, comp: Compilation, number: int, guard, title: str | None) -> Path:
        self._apply_trim(comp.segments)
        return self._render_robust(comp.segments, number, guard, title)

    def _library_titles(self) -> dict[str, str]:
        if self._titles is None:
            try:
                self.collect_queue()
            except Exception as exc:
                self.log.warning("Titres Medal indisponibles : %s", exc)
                self._titles = {}
        return self._titles or {}

    def _video_for_entry(self, entry: dict, guard) -> tuple[Path, str | None]:
        """Vidéo d'un numéro déjà publié sur TikTok : cache, sinon nouveau montage des mêmes clips."""
        number = int(entry["number"])
        min_clip = float(self.cfg["min_clip_seconds"])
        stored = [c for c in entry.get("clips") or [] if float(c.get("duration") or 0) >= min_clip]
        if not stored:
            raise ClipUnavailable("aucun clip vidéo enregistré pour cette vidéo")
        titles = self._library_titles()
        title = entry.get("title")
        if title is None:
            for c in stored:
                title = captions.clean_title(c.get("title") or titles.get(c["key"]))
                if title:
                    break
        # Le cache convient si les clips, extraits et titre sont les mêmes.
        video, manifest = self._cache_paths(number)
        if video.exists() and manifest.exists():
            try:
                sig = json.loads(manifest.read_text(encoding="utf-8")).get("signature") or {}
                keys = [s[0] for s in sig.get("segments", [])]
                if sig.get("version") == RENDER_VERSION and keys == [c["key"] for c in stored] \
                        and sig.get("title") == title:
                    self.log.info("Vidéo #%d déjà montée : %s", number, video.name)
                    return video, title
            except (OSError, ValueError):
                pass
        from .video import RenderError, find_ffmpeg, probe
        ffmpeg = find_ffmpeg(self.cfg["ffmpeg_path"])
        segments: list[Segment] = []
        try:
            for c in stored:
                path = Path(c["path"]) if c.get("path") else None
                downloaded = False
                if not (path and path.exists()):
                    if not c.get("medal_id"):
                        raise ClipUnavailable(f"fichier {path} introuvable")
                    path = self.temp_dir / "downloads" / f"{c['medal_id']}.mp4"
                    if not path.exists():
                        MedalOnline(self.cfg).download(c["medal_id"], path, guard, self._user_id)
                    downloaded = True
                try:
                    info = probe(ffmpeg, path)
                except RenderError as exc:
                    if downloaded:   # téléchargement abîmé : supprimé et refait au prochain essai
                        path.unlink(missing_ok=True)
                        raise RenderError(f"vidéo téléchargée illisible ({c['medal_id']}) : {exc}") from exc
                    raise ClipUnavailable(f"vidéo illisible : {exc}") from exc
                clip = Clip(key=c["key"], recorded_at=now_local(), source=c.get("source") or "online",
                            moment=c["key"], path=None, remote_id=c.get("medal_id"), title=c.get("title"))
                start = float(c.get("start") or 0.0)
                duration = min(float(c.get("duration") or info.duration), max(0.0, info.duration - start))
                segments.append(Segment(clip=clip, path=path, duration=duration, info=info,
                                        downloaded=downloaded, start=start))
            self._apply_trim(segments)
            video = self._render_robust(segments, number, guard, title)
        finally:
            self._delete_downloads(segments)
        return video, title

    def _delete_downloads(self, segments) -> None:
        for segment in segments:
            if segment.downloaded:
                segment.path.unlink(missing_ok=True)

    def _cleanup_renders(self) -> None:
        """Supprime les vidéos montées que toutes les plateformes ont publiées."""
        published = {int(p["number"]) for p in self.state.data["published"]}
        for video in self.output_dir.glob("video_*.mp4"):
            m = re.fullmatch(r"video_(\d+)", video.stem)
            if not m:
                continue
            n = int(m.group(1))
            if n not in published:
                continue           # vidéo à venir (aperçu --preview) : gardée
            if all(n in self.state.platform_done(p) for p in self.cfg["platforms"] if p != "tiktok"):
                video.unlink(missing_ok=True)
                video.with_suffix(".json").unlink(missing_ok=True)
        # anciens noms de fichiers (avant le cache)
        for old in self.output_dir.glob("clip_*.mp4"):
            old.unlink(missing_ok=True)

    def _notify(self) -> None:
        if not self.notes or self.test_run:
            return
        from .notify import send
        levels = {lvl for lvl, _ in self.notes}
        level = "error" if "error" in levels else "warning" if "warning" in levels else "success"
        icons = {"success": "✓", "warning": "⚠", "error": "✗", "info": "•"}
        lines = [f"{icons.get(lvl, '•')} {text}" for lvl, text in self.notes]
        try:
            send(self.cfg, "1 day 1 clip", lines, level)
        except Exception as exc:
            self.log.debug("Notification impossible : %s", exc)


def main(argv=None) -> int:
    args = parse_args(argv)
    app = App(args)
    if args.status:
        return app.status()
    if args.skip:
        return app.skip()
    with single_instance(PROJECT_ROOT / "temp" / ".lock") as acquired:
        if not acquired:
            app.log.info("Une autre exécution est déjà en cours : sortie.")
            return EXIT_OK
        if args.login is not None:   # même verrou : la tâche horaire n'ouvre pas le profil en parallèle
            return app.login()
        try:
            if args.preview is not None:
                return app.preview()
            return app.run()
        except Exception as exc:  # dernier filet : tout est journalisé
            app.log.exception("Erreur inattendue : %s", exc)
            if not app.readonly:
                app.state.log_event("ERROR", f"Erreur inattendue : {exc}")
                app.state.save()
                app.note("error", f"Erreur inattendue : {exc}"[:220])
                app._notify()
            return EXIT_ERROR
        finally:
            shutil.rmtree(app.temp_dir / "medal_db", ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
