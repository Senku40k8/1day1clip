"""Publication sur TikTok via le site web (TikTok Studio) piloté par Playwright.

Un profil de navigateur dédié (browser_profile/) garde ta session TikTok :
connecte-toi une fois avec `python main.py --login`.

TikTok modifie régulièrement son interface : chaque étape essaie plusieurs
sélecteurs (anglais + français) et une capture d'écran est enregistrée dans
logs/ à chaque publication pour vérifier ce qui s'est passé.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path

from .logs import get_logger

LOGIN_URL = "https://www.tiktok.com/login"
POST_BUTTON = 'button[data-e2e="post_video_button"]'
EDITOR = 'div[contenteditable="true"]'
HASHTAG_POPUP = ('[class*="mention-list-popover"], [class*="hashtag-suggestion"], '
                 '[class*="HashtagSuggestion"], [data-e2e*="hashtag"]')
# Fenêtres à fermer si elles apparaissent (jamais « Cancel » : ça annulerait l'upload).
DISMISS_TEXTS = re.compile(
    r"^(Not now|Pas maintenant|Plus tard|Got it|J['’]ai compris|Compris|"
    r"Decline optional cookies|Refuser les cookies optionnels|Allow all|Autoriser tous les cookies)$",
    re.IGNORECASE)
# Visites guidées « nouveautés » (react-joyride) : leur voile bloque les clics.
TOUR_BUTTONS = ('.react-joyride__tooltip button[data-action="primary"], '
                '.react-joyride__tooltip button[data-action="skip"], '
                '.react-joyride__tooltip button[data-action="close"]')
TOUR_NODES = "#react-joyride-portal, .react-joyride__overlay, .react-joyride__spotlight, .__floater"
# Vérification automatique de TikTok après l'upload (~30 s) : publier avant la fin
# ouvre la fenêtre « Continuer à publier ? ». On attend donc qu'elle soit terminée.
CHECKING_TEXTS = re.compile(
    r"(Vérification en cours|Les vérifications ne peuvent commencer|Checking in progress|"
    r"Checks can only start|We're checking|Checking\.\.\.)", re.IGNORECASE)
CONTENT_URL = "https://www.tiktok.com/tiktokstudio/content"
CONFIRM_DIALOG = re.compile(r"(Continuer à publier|Continue to post|Publier maintenant|Post now)", re.IGNORECASE)
POST_NOW_TEXTS = re.compile(r"^(Post now|Publier maintenant|Publier quand même|Post anyway)$", re.IGNORECASE)
SUCCESS_TEXTS = re.compile(
    r"(Your video has been (uploaded|published|posted)|Video published|Video posted|"
    r"Vidéo publiée|Votre vidéo a été (publiée|mise en ligne)|Manage your posts|Gérer vos publications)",
    re.IGNORECASE)


class TikTokError(Exception):
    pass


class NotLoggedIn(TikTokError):
    pass


@dataclass
class PublishResult:
    posted: bool
    confirmed: bool
    screenshot: Path | None


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\u00a0", " ")).strip()


class TikTokUploader:
    def __init__(self, cfg, profile_dir: Path, logs_dir: Path, guard=None):
        self.cfg = cfg
        self.profile_dir = profile_dir
        self.logs_dir = logs_dir
        self.guard = guard
        self.log = get_logger()

    # --- navigateur --------------------------------------------------------
    def _launch(self, pw, headless: bool, offscreen: bool = True):
        args = ["--disable-blink-features=AutomationControlled"]
        if offscreen and self.cfg["browser_offscreen"] and not headless:
            args.append("--window-position=-2400,-2400")
        opts = dict(user_data_dir=str(self.profile_dir), headless=headless, args=args,
                    ignore_default_args=["--enable-automation"], viewport={"width": 1366, "height": 900},
                    accept_downloads=False)
        channel = self.cfg["browser_channel"]
        if channel:
            try:
                return pw.chromium.launch_persistent_context(channel=channel, **opts)
            except Exception as exc:
                self.log.warning("Navigateur « %s » indisponible (%s), repli sur Chromium.", channel, exc)
        return pw.chromium.launch_persistent_context(**opts)

    @staticmethod
    def _logged_in(context) -> bool:
        return any(c["name"] == "sessionid" and c.get("value") for c in context.cookies("https://www.tiktok.com"))

    def _check_game(self) -> None:
        if self.guard is not None:
            self.guard.check()

    def _screenshot(self, page, name: str) -> Path | None:
        try:
            self.logs_dir.mkdir(parents=True, exist_ok=True)
            path = self.logs_dir / f"{time.strftime('%Y%m%d-%H%M%S')}-{name}.png"
            page.screenshot(path=str(path), full_page=True)
            return path
        except Exception:
            return None

    # --- connexion manuelle --------------------------------------------------
    def login(self) -> bool:
        from playwright.sync_api import sync_playwright
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        with sync_playwright() as pw:
            ctx = self._launch(pw, headless=False, offscreen=False)   # tu dois voir la fenêtre
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(LOGIN_URL)
            print("\nConnecte-toi à TikTok dans la fenêtre ouverte (le QR code depuis l'app est le plus simple).")
            print("La fenêtre se fermera toute seule une fois la connexion détectée (10 min max).\n")
            deadline = time.monotonic() + 600
            ok = False
            while time.monotonic() < deadline:
                try:
                    if self._logged_in(ctx):
                        ok = True
                        break
                    page.wait_for_timeout(2000)
                except Exception:
                    break  # fenêtre fermée à la main
            if ok:
                page.wait_for_timeout(3000)  # laisse TikTok finir d'écrire ses cookies
            ctx.close()
        return ok

    # --- helpers de page -------------------------------------------------------
    def _dismiss_popups(self, page) -> None:
        try:
            loc = page.get_by_role("button", name=DISMISS_TEXTS)
            for i in range(min(loc.count(), 3)):
                el = loc.nth(i)
                if el.is_visible():
                    self.log.debug("Fenêtre fermée : %s", el.inner_text(timeout=1000))
                    el.click(timeout=2000)
        except Exception:
            pass
        # Visite guidée : on clique son bouton, et si le voile reste, on le retire.
        try:
            tour = page.locator(TOUR_BUTTONS)
            for i in range(min(tour.count(), 3)):
                if tour.nth(i).is_visible():
                    tour.nth(i).click(timeout=2000)
                    self.log.debug("Visite guidée TikTok fermée.")
                    page.wait_for_timeout(300)
            if page.locator(TOUR_NODES).count():
                page.evaluate("s => document.querySelectorAll(s).forEach(e => e.remove())", TOUR_NODES)
        except Exception:
            pass

    def _find_file_input(self, page, timeout_s: float = 60):
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            for frame in page.frames:
                loc = frame.locator('input[type="file"]')
                try:
                    if loc.count():
                        return loc.first
                except Exception:
                    continue
            self._dismiss_popups(page)
            page.wait_for_timeout(1000)
        raise TikTokError("champ d'upload introuvable (l'interface TikTok a peut-être changé)")

    @staticmethod
    def _post_button_ready(page) -> bool:
        btn = page.locator(POST_BUTTON)
        try:
            if not btn.count() or not btn.first.is_visible():
                return False
            b = btn.first
            if not b.is_enabled():
                return False
            for attr in ("aria-disabled", "data-disabled", "disabled"):
                val = b.get_attribute(attr)
                if val is not None and val != "false":
                    return False
            return True
        except Exception:
            return False

    def _wait_upload_done(self, page) -> None:
        timeout = float(self.cfg["upload_timeout_minutes"]) * 60
        deadline = time.monotonic() + timeout
        ready_since = None
        while time.monotonic() < deadline:
            self._check_game()
            self._dismiss_popups(page)
            if self._post_button_ready(page):
                ready_since = ready_since or time.monotonic()
                if time.monotonic() - ready_since >= 3:   # bouton actif de façon stable
                    return
            else:
                ready_since = None
            page.wait_for_timeout(1500)
        raise TikTokError("l'upload n'est pas terminé après %d min" % (timeout / 60))

    def _editor_text(self, page) -> str:
        return _normalize(page.locator(EDITOR).first.inner_text(timeout=5000))

    def _clear_editor(self, page) -> None:
        editor = page.locator(EDITOR).first
        self._dismiss_popups(page)
        try:
            editor.click(timeout=5000)
        except Exception:
            self._dismiss_popups(page)   # une fenêtre est apparue entre-temps
            editor.click(timeout=10000)
        page.keyboard.press("Control+A")
        page.keyboard.press("Delete")
        page.wait_for_timeout(300)

    def _type_caption(self, page, caption: str, select_hashtags: bool) -> None:
        self._clear_editor(page)
        lines = caption.split("\n")
        for n, line in enumerate(lines):
            self._type_line(page, line, select_hashtags)
            if n < len(lines) - 1:
                # un espace ferme une éventuelle liste de suggestions avant le retour à la ligne
                page.keyboard.type(" ")
                page.wait_for_timeout(300)
                page.keyboard.press("Enter")
                page.wait_for_timeout(150)
        page.wait_for_timeout(500)

    def _type_line(self, page, line: str, select_hashtags: bool) -> None:
        words = line.split(" ")
        for i, word in enumerate(words):
            last = i == len(words) - 1
            if word.startswith("#") and len(word) > 1 and select_hashtags:
                page.keyboard.type(word, delay=40)
                try:
                    page.locator(HASHTAG_POPUP).first.wait_for(state="visible", timeout=3000)
                    page.wait_for_timeout(800)
                    page.keyboard.press("Enter")   # valide la suggestion -> vrai hashtag cliquable
                    page.wait_for_timeout(300)
                    text = page.locator(EDITOR).first.inner_text(timeout=2000)
                    if not text.endswith((" ", "\u00a0")) and not last:
                        page.keyboard.type(" ")
                    continue
                except Exception:
                    pass
                if not last:
                    page.keyboard.type(" ")
            else:
                page.keyboard.type(word + ("" if last else " "), delay=25)

    def _set_caption(self, page, caption: str) -> None:
        page.locator(EDITOR).first.wait_for(state="visible", timeout=60000)
        expected = _normalize(caption)
        if self.cfg["hashtag_mode"] == "select":
            self._type_caption(page, caption, select_hashtags=True)
            if self._editor_text(page) == expected:
                return
            self.log.warning("Légende modifiée par les suggestions TikTok, nouvelle saisie en texte brut.")
        self._type_caption(page, caption, select_hashtags=False)
        got = self._editor_text(page)
        if got != expected:
            raise TikTokError(f"légende incorrecte dans l'éditeur : {got!r}")

    @staticmethod
    def _visible_text(page, pattern) -> bool:
        """Texte réellement affiché ? (TikTok garde dans la page des statuts masqués,
        par ex. « Vérification en cours » reste présent mais caché une fois terminé.)"""
        try:
            loc = page.get_by_text(pattern)
            return any(loc.nth(i).is_visible() for i in range(min(loc.count(), 10)))
        except Exception:
            return False

    def _wait_checks(self, page) -> None:
        """Attend (brièvement) la fin de la vérification de contenu de TikTok.

        Elle prend ~30 s ; l'attendre évite la fenêtre « Continuer à publier ? ». Au-delà de
        `tiktok_check_wait_seconds`, on publie quand même (la vérification finit après).
        """
        timeout_s = float(self.cfg["tiktok_check_wait_seconds"])
        if timeout_s <= 0:
            return
        deadline = time.monotonic() + timeout_s
        announced = False
        while time.monotonic() < deadline:
            self._check_game()
            self._dismiss_popups(page)
            checking = self._visible_text(page, CHECKING_TEXTS)
            if not checking:
                if announced:
                    self.log.info("Vérification TikTok terminée.")
                return
            if not announced:
                self.log.info("Vérification du contenu par TikTok en cours, attente avant de publier...")
                announced = True
            page.wait_for_timeout(3000)
        self.log.info("Vérification TikTok toujours en cours après %d s : publication quand même.", timeout_s)

    def _confirm_dialog_button(self, page):
        """Bouton « Publier maintenant » de la fenêtre « Continuer à publier ? », s'il est affiché."""
        for sel in ('[role="dialog"]', '[class*="TUXModal"]', '[class*="modal"]', '[class*="Modal"]'):
            try:
                box = page.locator(sel).filter(has_text=CONFIRM_DIALOG)
                for i in range(min(box.count(), 3)):
                    btn = box.nth(i).get_by_role("button", name=POST_NOW_TEXTS)
                    if btn.count() and btn.first.is_visible():
                        return btn.first
            except Exception:
                continue
        try:
            btn = page.get_by_role("button", name=POST_NOW_TEXTS)
            if btn.count() and btn.last.is_visible():
                return btn.last
        except Exception:
            pass
        return None

    def _wait_confirmation(self, page, timeout_s: float = 120) -> bool:
        deadline = time.monotonic() + timeout_s
        clicks, last_click = 0, 0.0
        while time.monotonic() < deadline:
            try:
                if "/tiktokstudio/content" in page.url or "/creator-center/content" in page.url:
                    return True
                if page.get_by_text(SUCCESS_TEXTS).count():
                    return True
                btn = self._confirm_dialog_button(page)
                # un clic, puis on laisse 10 s à TikTok avant d'en refaire un (3 max)
                if btn is not None and clicks < 3 and time.monotonic() - last_click > 10:
                    clicks += 1
                    last_click = time.monotonic()
                    self.log.info("Fenêtre « Continuer à publier ? » : clic sur « Publier maintenant » (%d/3).", clicks)
                    if clicks == 1:
                        btn.click(timeout=5000)
                    elif clicks == 2:
                        btn.dispatch_event("click")
                    else:
                        btn.focus()
                        page.keyboard.press("Enter")
            except Exception as exc:
                self.log.debug("Confirmation : %s", exc)
            page.wait_for_timeout(1500)
        return False

    @staticmethod
    def _caption_marker(caption: str) -> re.Pattern:
        """Première ligne de la légende (« 1 day 1 clip #N »), pour retrouver la vidéo en ligne."""
        first = _normalize(caption.split("\n")[0])
        return re.compile(re.escape(first) + r"(?!\d)")

    def _is_online(self, page, caption: str) -> bool:
        """La vidéo apparaît-elle dans la liste des publications de TikTok Studio ?"""
        marker = self._caption_marker(caption)
        try:
            page.goto(CONTENT_URL, wait_until="domcontentloaded")
            for _ in range(8):
                page.wait_for_timeout(2500)
                self._dismiss_popups(page)
                if marker.search(_normalize(page.inner_text("body"))):
                    return True
        except Exception as exc:
            self.log.debug("Lecture de TikTok Studio impossible : %s", exc)
        return False

    # --- publication -----------------------------------------------------------
    def publish(self, video: Path, caption: str, submit: bool = True) -> PublishResult:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            ctx = self._launch(pw, headless=bool(self.cfg["browser_headless"]))
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.set_default_timeout(30000)
            try:
                if not self._logged_in(ctx):
                    raise NotLoggedIn("session TikTok absente : lance `python main.py --login`")
                page.goto(self.cfg["tiktok_upload_url"], wait_until="domcontentloaded")
                page.wait_for_timeout(3000)
                if "/login" in page.url:
                    raise NotLoggedIn("TikTok redirige vers la connexion : relance `python main.py --login`")
                self._check_game()

                # Garde-fou anti-doublon : la vidéo est-elle déjà en ligne ?
                if submit and self._is_online(page, caption):
                    self.log.warning("« %s » est déjà sur TikTok : rien n'est republié.",
                                     _normalize(caption.split("\n")[0]))
                    return PublishResult(True, True, self._screenshot(page, "already-online"))
                if submit:
                    page.goto(self.cfg["tiktok_upload_url"], wait_until="domcontentloaded")
                    page.wait_for_timeout(3000)

                self.log.info("Upload de %s sur TikTok...", video.name)
                self._find_file_input(page).set_input_files(str(video))
                self._wait_upload_done(page)
                self.log.info("Upload terminé, saisie de la légende.")
                self._set_caption(page, caption)
                self._dismiss_popups(page)
                self._wait_checks(page)

                if not submit:
                    shot = self._screenshot(page, "no-publish")
                    self.log.info("--no-publish : arrêt avant le clic sur Publier (capture : %s).", shot)
                    return PublishResult(False, False, shot)

                self._check_game()
                if not self._post_button_ready(page):
                    raise TikTokError("bouton Publier inactif après la saisie de la légende")
                page.locator(POST_BUTTON).first.click()
                self.log.info("Clic sur Publier effectué, attente de la confirmation...")
                confirmed = self._wait_confirmation(page)
                shot = self._screenshot(page, "published" if confirmed else "unconfirmed")
                if not confirmed:
                    # Vérité terrain : la liste des publications de TikTok Studio.
                    if self._is_online(page, caption):
                        self.log.info("Vidéo retrouvée dans TikTok Studio : publication confirmée.")
                        return PublishResult(True, True, shot)
                    raise TikTokError("TikTok n'a pas publié la vidéo (absente de TikTok Studio) : "
                                      f"nouvel essai à la prochaine exécution (capture : {shot}).")
                return PublishResult(True, confirmed, shot)
            except Exception:
                self._screenshot(page, "error")
                raise
            finally:
                ctx.close()
