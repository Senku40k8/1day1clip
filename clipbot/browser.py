"""Navigateur partagé par toutes les plateformes (TikTok, YouTube, Instagram, Facebook).

Un seul profil de navigateur (browser_profile/) garde toutes les sessions : tu te
connectes une fois à chaque site avec `python main.py --login`, et les publications
suivantes réutilisent ces sessions. Le script ne voit jamais tes mots de passe.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path

from .logs import get_logger

# Page de connexion et cookie qui prouve que la session est ouverte, par plateforme.
SITES: dict[str, dict] = {
    "tiktok": {"name": "TikTok", "login": "https://www.tiktok.com/login",
               "cookie_url": "https://www.tiktok.com", "cookies": ("sessionid",)},
    "youtube": {"name": "YouTube", "login": "https://studio.youtube.com/",
                "cookie_url": "https://www.youtube.com", "cookies": ("LOGIN_INFO", "SAPISID", "__Secure-3PAPISID")},
    "instagram": {"name": "Instagram", "login": "https://www.instagram.com/accounts/login/",
                  "cookie_url": "https://www.instagram.com", "cookies": ("sessionid",)},
    "facebook": {"name": "Facebook", "login": "https://www.facebook.com/login/",
                 "cookie_url": "https://www.facebook.com", "cookies": ("c_user",)},
}


class PublishError(Exception):
    """Échec de publication (nouvel essai à la prochaine exécution)."""


class NotLoggedIn(PublishError):
    """Session absente ou expirée : `python main.py --login <plateforme>`."""


class WrongAccount(PublishError):
    """Le compte actif n'est pas le compte autorisé : publication refusée."""


@dataclass
class PublishResult:
    posted: bool                 # clic final effectué (ou vidéo déjà en ligne)
    confirmed: bool              # publication vérifiée
    screenshot: Path | None = None
    url: str | None = None


def normalize(text: str) -> str:
    from .captions import normalize as _n
    return _n(text)


def launch(pw, cfg, profile_dir: Path, headless: bool = False, offscreen: bool = True):
    """Contexte persistant (Edge par défaut), sans les marqueurs d'automatisation."""
    log = get_logger()
    profile_dir.mkdir(parents=True, exist_ok=True)
    args = ["--disable-blink-features=AutomationControlled"]
    if offscreen and cfg["browser_offscreen"] and not headless:
        args.append("--window-position=-2400,-2400")
    opts = dict(user_data_dir=str(profile_dir), headless=headless, args=args,
                ignore_default_args=["--enable-automation"], viewport={"width": 1366, "height": 900},
                accept_downloads=False)
    channel = cfg["browser_channel"]
    if channel:
        try:
            return pw.chromium.launch_persistent_context(channel=channel, **opts)
        except Exception as exc:
            log.warning("Navigateur « %s » indisponible (%s), repli sur Chromium.", channel, exc)
    return pw.chromium.launch_persistent_context(**opts)


def logged_in(ctx, platform: str) -> bool:
    site = SITES[platform]
    try:
        cookies = ctx.cookies(site["cookie_url"])
    except Exception:
        return False
    names = {c["name"] for c in cookies if c.get("value")}
    return any(name in names for name in site["cookies"])


def cookie(ctx, url: str, name: str) -> str | None:
    try:
        for c in ctx.cookies(url):
            if c["name"] == name and c.get("value"):
                return c["value"]
    except Exception:
        pass
    return None


def screenshot(page, logs_dir: Path, name: str) -> Path | None:
    try:
        logs_dir.mkdir(parents=True, exist_ok=True)
        path = logs_dir / f"{time.strftime('%Y%m%d-%H%M%S')}-{name}.png"
        page.screenshot(path=str(path), full_page=False)
        return path
    except Exception:
        return None


class BrowserSession:
    """Un navigateur pour toute l'exécution, ouvert seulement si une plateforme en a besoin.

    Chaque plateforme travaille dans son propre onglet, fermé ensuite. Un onglet vide
    reste ouvert pour que le navigateur ne se ferme pas entre deux plateformes.
    """

    def __init__(self, cfg, profile_dir: Path):
        self.cfg = cfg
        self.profile_dir = profile_dir
        self._pw = None
        self._ctx = None
        self._closed = False
        self.log = get_logger()

    def __enter__(self) -> "BrowserSession":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    @property
    def context(self):
        if self._ctx is not None and not self._closed:
            return self._ctx
        self._ctx = None
        if self._pw is None:
            from playwright.sync_api import sync_playwright
            self._pw = sync_playwright().start()
        ctx = launch(self._pw, self.cfg, self.profile_dir, headless=bool(self.cfg["browser_headless"]))
        self._closed = False
        ctx.on("close", lambda *_: setattr(self, "_closed", True))
        if not ctx.pages:
            ctx.new_page()   # onglet « gardien » : le navigateur reste ouvert entre deux plateformes
        self._ctx = ctx
        return ctx

    def new_page(self, timeout_ms: int = 30000):
        ctx = self.context
        try:
            page = ctx.new_page()
        except Exception:   # navigateur tombé : on le relance une fois
            self._closed = True
            page = self.context.new_page()
        page.set_default_timeout(timeout_ms)
        return page

    def close(self) -> None:
        if self._ctx is not None:
            try:
                self._ctx.close()
            except Exception:
                pass
            self._ctx = None
        if self._pw is not None:
            try:
                self._pw.stop()
            except Exception:
                pass
            self._pw = None


# --- outils de saisie et de vérification ------------------------------------------
def type_multiline(page, lines: list[str], delay_ms: int = 0) -> None:
    """Saisit des lignes dans l'éditeur qui a le focus (Entrée entre deux lignes)."""
    for i, line in enumerate(lines):
        if line:
            if delay_ms:
                page.keyboard.type(line, delay=delay_ms)
            else:
                page.keyboard.insert_text(line)
        if i < len(lines) - 1:
            page.keyboard.press("Enter")
        page.wait_for_timeout(120)


def clear_and_type(page, locator, text: str) -> None:
    """Vide un champ éditable (contenteditable) et y saisit `text` (lignes séparées par \\n)."""
    locator.click()
    page.keyboard.press("Control+A")
    page.keyboard.press("Delete")
    page.wait_for_timeout(200)
    type_multiline(page, text.split("\n"))
    page.wait_for_timeout(400)


def switches_on(root) -> list:
    """Interrupteurs (role=switch / cases à cocher) actuellement activés sous `root`."""
    on = []
    loc = root.locator('input[type="checkbox"], [role="switch"]')
    for i in range(loc.count()):
        el = loc.nth(i)
        try:
            tag = el.evaluate("e => e.tagName.toLowerCase()")
            if tag == "input":
                checked = el.is_checked()
            else:
                checked = (el.get_attribute("aria-checked") or "").lower() == "true"
            if checked:
                on.append(el)
        except Exception:
            continue
    return on


def force_switches_off(page, root, what: str) -> int:
    """Désactive tous les interrupteurs sous `root` et vérifie. Lève PublishError sinon."""
    changed = 0
    for _ in range(3):
        on = switches_on(root)
        if not on:
            return changed
        for el in on:
            try:
                el.click(timeout=5000, force=True)
                changed += 1
                page.wait_for_timeout(500)
            except Exception:
                continue
    if switches_on(root):
        raise PublishError(f"{what} : impossible de désactiver une option de partage")
    return changed


def visible_text(page, pattern: re.Pattern, limit: int = 10) -> bool:
    try:
        loc = page.get_by_text(pattern)
        return any(loc.nth(i).is_visible() for i in range(min(loc.count(), limit)))
    except Exception:
        return False


# --- connexion manuelle ------------------------------------------------------------------
def login(cfg, profile_dir: Path, platforms: list[str], timeout_min: float = 30) -> dict[str, bool]:
    """Ouvre un onglet de connexion par plateforme et attend que tu fermes la fenêtre.

    Renvoie, pour chaque plateforme, si une session est détectée.
    """
    from playwright.sync_api import sync_playwright
    log = get_logger()
    status = {p: False for p in platforms}
    with sync_playwright() as pw:
        ctx = launch(pw, cfg, profile_dir, headless=False, offscreen=False)   # fenêtre visible
        closed = {"flag": False}
        ctx.on("close", lambda *_: closed.update(flag=True))
        first = ctx.pages[0] if ctx.pages else ctx.new_page()
        for i, platform in enumerate(platforms):
            page = first if i == 0 else ctx.new_page()
            try:
                page.goto(SITES[platform]["login"], wait_until="domcontentloaded")
            except Exception as exc:
                log.warning("%s : page de connexion injoignable (%s).", SITES[platform]["name"], exc)
        print("\nUne fenêtre s'est ouverte avec un onglet par site : " +
              ", ".join(SITES[p]["name"] for p in platforms) + ".")
        if "instagram" in platforms and cfg["instagram_account"]:
            print(f"Instagram : le compte ACTIF doit être « {cfg['instagram_account']} » "
                  "(sinon la publication Instagram est refusée).")
        print("Connecte-toi dans chaque onglet, puis FERME LA FENÊTRE quand tout est prêt "
              f"(fermeture automatique après {timeout_min:g} min).\n")
        deadline = time.monotonic() + timeout_min * 60
        while time.monotonic() < deadline and not closed["flag"]:
            try:
                for platform in platforms:
                    status[platform] = logged_in(ctx, platform) or status[platform]
                if not ctx.pages:
                    break
                ctx.pages[0].wait_for_timeout(2000)
            except Exception:
                break   # fenêtre fermée
        if not closed["flag"]:
            try:
                ctx.close()
            except Exception:
                pass
    for platform, ok in status.items():
        log.info("Connexion %s : %s.", SITES[platform]["name"], "OK" if ok else "NON détectée")
    return status
