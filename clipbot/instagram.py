"""Publication de Reels sur Instagram (site web piloté par Playwright).

SÉCURITÉ COMPTE : plusieurs comptes Instagram peuvent partager la même session
(« Basculer »). Le script ne change JAMAIS de compte et publie uniquement si le
compte actif est exactement `instagram_account` :
  1. la page du profil `instagram_account` doit afficher « Modifier le profil »
     (ce bouton n'apparaît que sur son propre profil) ;
  2. le formulaire de publication doit afficher ce même nom, et aucun compte de
     `instagram_forbidden_accounts` ;
  3. l'identifiant de session (cookie ds_user_id) ne doit pas changer entre la
     vérification et le clic sur « Partager ».
Les options « Partager sur Facebook » (profil personnel) sont toujours désactivées.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from .browser import (NotLoggedIn, PublishError, PublishResult, WrongAccount, cookie, force_switches_off,
                      logged_in, screenshot, type_multiline)
from .captions import normalize
from .logs import get_logger

HOME = "https://www.instagram.com/"
CREATE_ICONS = ('svg[aria-label="Nouvelle publication"]', 'svg[aria-label="Publication"]',
                'svg[aria-label="Créer"]', 'svg[aria-label="New post"]', 'svg[aria-label="Create"]')
DIALOG = '[role="dialog"]'
CAPTION_BOX = ('div[role="textbox"][aria-label^="Ajoutez une légende"], '
               'div[role="textbox"][aria-label^="Write a caption"], div[role="textbox"][contenteditable="true"]')
OK_TEXT = re.compile(r"^(OK)$")
NEXT_TEXT = re.compile(r"^(Suivant|Next)$")
SHARE_TEXT = re.compile(r"^(Partager|Share)$")
SHARED = re.compile(r"(Votre reel a été partagé|Votre publication a été partagée|Reel partagé|"
                    r"Your reel has been shared|Your post has been shared|Reel shared)", re.IGNORECASE)
SHARE_FAILED = re.compile(r"(n'a pas pu être partagé|could not be shared|Something went wrong|"
                          r"Une erreur s'est produite)", re.IGNORECASE)
DISCARD = re.compile(r"^(Abandonner|Discard)$")
POSTS_COUNT = re.compile(r"([\d\s\u202f.,]+)\s*(publications?|posts?)", re.IGNORECASE)


class InstagramError(PublishError):
    pass


class InstagramUploader:
    name = "Instagram"

    def __init__(self, cfg, logs_dir: Path, guard=None):
        self.cfg = cfg
        self.logs_dir = logs_dir
        self.guard = guard
        self.log = get_logger()
        self.account = cfg["instagram_account"]
        self.forbidden = set(cfg["instagram_forbidden_accounts"])

    def _check_game(self) -> None:
        if self.guard is not None:
            self.guard.check()

    def _screenshot(self, page, name: str) -> Path | None:
        return screenshot(page, self.logs_dir, "instagram-" + name)

    # --- identité ------------------------------------------------------------------
    def _session_id(self, page) -> str | None:
        return cookie(page.context, "https://www.instagram.com", "ds_user_id")

    def verify_account(self, page) -> tuple[str, int | None]:
        """Vérifie que le compte actif est `instagram_account`. Renvoie (ds_user_id, nb de publications)."""
        if not self.account:
            raise WrongAccount("instagram_account n'est pas renseigné dans config.json : publication refusée")
        if not logged_in(page.context, "instagram"):
            raise NotLoggedIn("session Instagram absente : lance `python main.py --login instagram`")
        page.goto(f"https://www.instagram.com/{self.account}/", wait_until="domcontentloaded")
        own, count = False, None
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if "/accounts/login" in page.url:
                raise NotLoggedIn("Instagram demande de se reconnecter : `python main.py --login instagram`")
            edit = page.locator('main a[href="/accounts/edit/"], header a[href="/accounts/edit/"]')
            header = page.locator("main header")
            if header.count() and header.first.is_visible():
                own = edit.count() > 0
                m = POSTS_COUNT.search(header.first.inner_text())
                if m:
                    digits = re.sub(r"\D", "", m.group(1))
                    count = int(digits) if digits else None
                if own or time.monotonic() > deadline - 20:
                    break
            page.wait_for_timeout(1000)
        sid = self._session_id(page)
        if not own or not sid:
            raise WrongAccount(f"le compte Instagram actif n'est pas « {self.account} » : publication refusée "
                               f"(ouvre `python main.py --login instagram` et bascule toi-même sur {self.account})")
        return sid, count

    def _check_dialog_identity(self, page, dialog, caption_box) -> None:
        text = normalize(dialog.inner_text())
        typed = normalize(caption_box.inner_text())
        if typed:
            text = text.replace(typed, " ")      # seule l'interface compte, pas la légende saisie
        names = set(re.findall(r"[\w.]+", text.lower()))
        if self.account not in names:
            raise WrongAccount(f"le formulaire Instagram n'affiche pas le compte « {self.account} » : "
                               "publication refusée")
        bad = names & self.forbidden
        if bad:
            raise WrongAccount(f"compte interdit dans le formulaire Instagram ({', '.join(sorted(bad))}) : "
                               "publication refusée")

    # --- formulaire ------------------------------------------------------------------
    def _dialog(self, page):
        dialogs = page.locator(DIALOG)
        for i in range(dialogs.count() - 1, -1, -1):
            d = dialogs.nth(i)
            try:
                if d.is_visible() and d.locator('input[type="file"], [role="button"], button').count():
                    return d
            except Exception:
                continue
        return dialogs.last

    def _click_text(self, page, pattern: re.Pattern) -> bool:
        for role in ("button",):
            loc = page.locator(DIALOG).get_by_role(role, name=pattern)
            for i in range(loc.count() - 1, -1, -1):
                el = loc.nth(i)
                try:
                    if el.is_visible():
                        el.click()
                        return True
                except Exception:
                    continue
        return False

    def _open_composer(self, page) -> None:
        page.goto(HOME, wait_until="domcontentloaded")
        page.wait_for_timeout(4000)
        for sel in CREATE_ICONS:
            icon = page.locator(sel)
            if icon.count():
                icon.first.click()
                break
        else:
            raise InstagramError("bouton « Créer » introuvable sur Instagram")
        page.wait_for_timeout(2000)
        # Certaines versions ouvrent un menu (Publication / Live / Pub) avant le dialogue.
        if not page.locator(f'{DIALOG} input[type="file"]').count():
            item = page.get_by_role("link", name=re.compile(r"^(Publication|Post)$")).or_(
                page.get_by_text(re.compile(r"^(Publication|Post)$")))
            if item.count():
                item.first.click()
                page.wait_for_timeout(2000)
        if not page.locator(f'{DIALOG} input[type="file"]').count():
            raise InstagramError("formulaire d'ajout de vidéo introuvable sur Instagram")

    def _to_caption_step(self, page):
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            self._check_game()
            box = page.locator(f"{DIALOG} {CAPTION_BOX}")
            if box.count() and box.first.is_visible():
                return box.first
            if self._click_text(page, OK_TEXT):       # « Les vidéos sont désormais partagées en tant que reels »
                page.wait_for_timeout(1500)
                continue
            if self._click_text(page, NEXT_TEXT):     # Rogner -> Modifier -> Légende
                page.wait_for_timeout(2500)
                continue
            page.wait_for_timeout(1500)
        raise InstagramError("étape « légende » d'Instagram introuvable")

    def _discard(self, page) -> None:
        try:
            page.keyboard.press("Escape")
            page.wait_for_timeout(1000)
            close = page.locator('svg[aria-label="Fermer"], svg[aria-label="Close"]')
            if page.get_by_role("button", name=DISCARD).count() == 0 and close.count():
                close.first.click()
                page.wait_for_timeout(1000)
            btn = page.get_by_role("button", name=DISCARD)
            if btn.count():
                btn.first.click()
                page.wait_for_timeout(1000)
        except Exception:
            pass

    def _wait_shared(self, page, timeout_s: float) -> bool:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if page.get_by_text(SHARED).count():
                return True
            if page.get_by_text(SHARE_FAILED).count():
                raise InstagramError("Instagram indique que le reel n'a pas pu être partagé")
            page.wait_for_timeout(2000)
        return False

    # --- publication -------------------------------------------------------------------
    def publish(self, page, video: Path, caption: str, number: int, submit: bool = True,
                on_submit=None) -> PublishResult:
        """`on_submit()` est appelé juste avant le clic final (l'appelant y note l'envoi en cours)."""
        try:
            sid, count_before = self.verify_account(page)
            self.log.info("Instagram : compte actif vérifié (%s).", self.account)
            self._check_game()
            self._open_composer(page)
            self.log.info("Upload de %s sur Instagram...", video.name)
            page.locator(f'{DIALOG} input[type="file"]').first.set_input_files(str(video))
            box = self._to_caption_step(page)
            dialog = self._dialog(page)

            expected = normalize(caption)
            for _ in range(2):
                box.click()
                page.keyboard.press("Control+A")
                page.keyboard.press("Delete")
                type_multiline(page, caption.split("\n"))
                page.wait_for_timeout(800)
                if normalize(box.inner_text()) == expected:
                    break
            else:
                raise InstagramError(f"légende incorrecte dans Instagram : {normalize(box.inner_text())!r}")
            # referme une éventuelle liste de suggestions de hashtags (clic sur le titre du dialogue)
            heading = dialog.get_by_role("heading")
            if heading.count():
                heading.first.click()
                page.wait_for_timeout(500)

            # « Partager sur » (Facebook perso), mention IA... : toujours désactivés.
            section = dialog.get_by_role("button", name=re.compile(r"^(Partager sur|Share to)"))
            if section.count() and not dialog.get_by_text(re.compile(r"^Facebook$")).count():
                section.first.click()      # section repliée : on l'ouvre pour voir ses interrupteurs
                page.wait_for_timeout(800)
            changed = force_switches_off(page, dialog, "Instagram")
            if changed:
                self.log.info("Instagram : %d option(s) de partage désactivée(s).", changed)

            self._check_dialog_identity(page, dialog, box)
            if self._session_id(page) != sid:
                raise WrongAccount("le compte Instagram a changé pendant la préparation : publication refusée")

            if not submit:
                shot = self._screenshot(page, "no-publish")
                self.log.info("--no-publish : arrêt avant le clic sur Partager (capture : %s).", shot)
                self._discard(page)
                return PublishResult(False, False, shot)

            self._check_game()
            share = dialog.get_by_role("button", name=SHARE_TEXT)
            if not share.count():
                raise InstagramError("bouton « Partager » introuvable")
            self.log.info("Clic sur Partager (Instagram, compte %s)...", self.account)
            if on_submit is not None:
                on_submit()
            share.first.click()
            timeout = float(self.cfg["upload_timeout_minutes"]) * 60
            confirmed = self._wait_shared(page, timeout)
            shot = self._screenshot(page, "published" if confirmed else "unconfirmed")
            if not confirmed:
                # Vérification : le nombre de publications du profil a augmenté ?
                _, count_after = self.verify_account(page)
                if count_before is not None and count_after is not None and count_after > count_before:
                    confirmed = True
                else:
                    raise InstagramError(f"partage Instagram non confirmé (capture : {shot})")
            page.keyboard.press("Escape")
            return PublishResult(True, confirmed, shot, f"https://www.instagram.com/{self.account}/reels/")
        except Exception:
            self._screenshot(page, "error")
            raise
