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
    def _launch(self, pw, headless: bool):
        args = ["--disable-blink-features=AutomationControlled"]
        if self.cfg["browser_offscreen"] and not headless:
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
            ctx = self._launch(pw, headless=False)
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
        words = caption.split(" ")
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
        page.wait_for_timeout(500)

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

    def _wait_confirmation(self, page, timeout_s: float = 180) -> bool:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                confirm = page.get_by_role("button", name=POST_NOW_TEXTS)
                if confirm.count() and confirm.first.is_visible():
                    self.log.info("Confirmation « Publier maintenant » validée.")
                    confirm.first.click()
                if "/tiktokstudio/content" in page.url or "/creator-center/content" in page.url:
                    return True
                if page.get_by_text(SUCCESS_TEXTS).count():
                    return True
            except Exception:
                pass
            page.wait_for_timeout(1500)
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

                self.log.info("Upload de %s sur TikTok...", video.name)
                self._find_file_input(page).set_input_files(str(video))
                self._wait_upload_done(page)
                self.log.info("Upload terminé, saisie de la légende.")
                self._set_caption(page, caption)
                self._dismiss_popups(page)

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
                return PublishResult(True, confirmed, shot)
            except Exception:
                self._screenshot(page, "error")
                raise
            finally:
                ctx.close()
