"""Publication de Reels sur une Page Facebook (site web piloté par Playwright).

SÉCURITÉ COMPTE : la vidéo est publiée en tant que Page (`facebook_page_id`),
jamais sur le profil personnel. Facebook indique l'identité active dans le cookie
`i_user` (identifiant de la Page quand on agit en tant que Page). Le script bascule
sur la Page si besoin (bouton « Basculer » de la Page), puis vérifie `i_user`
avant l'envoi et juste avant le clic sur « Publier ».
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from .browser import (NotLoggedIn, PublishError, PublishResult, WrongAccount, cookie, force_switches_off,
                      logged_in, screenshot, type_multiline)
from .captions import marker, normalize
from .logs import get_logger

FB = "https://www.facebook.com"
CREATE_URL = "https://www.facebook.com/reels/create/"
DESCRIPTION_BOX = ('div[role="textbox"][aria-label^="Décrivez votre reel"], '
                   'div[role="textbox"][aria-label^="Describe your reel"]')
SWITCH_TEXT = re.compile(r"^(Basculer|Switch|Switch now|Basculer maintenant)$")
NEXT_TEXT = re.compile(r"^(Suivant|Next)$")
PUBLISH_TEXT = re.compile(r"^(Publier|Publish|Post)$")
PUBLISHED = re.compile(r"(Votre reel (a été publié|est en ligne|est en cours de publication)|"
                       r"Reel publié|Your reel (has been|was) (published|shared|posted)|Your reel is live|"
                       r"publication de votre reel)", re.IGNORECASE)
UPLOADING = re.compile(r"(Importation|Téléversement|Téléchargement|Chargement|Uploading)\s*:?\s*(\d+)\s*%",
                       re.IGNORECASE)
FAILED = re.compile(r"(Impossible de publier|n'a pas pu être publié|couldn't be (published|posted)|"
                    r"Something went wrong|Une erreur s'est produite)", re.IGNORECASE)


class FacebookError(PublishError):
    pass


class FacebookUploader:
    name = "Facebook"

    def __init__(self, cfg, logs_dir: Path, guard=None):
        self.cfg = cfg
        self.logs_dir = logs_dir
        self.guard = guard
        self.log = get_logger()
        self.page_id = cfg["facebook_page_id"]

    def _check_game(self) -> None:
        if self.guard is not None:
            self.guard.check()

    def _screenshot(self, page, name: str) -> Path | None:
        return screenshot(page, self.logs_dir, "facebook-" + name)

    def _acting_as(self, page) -> str | None:
        return cookie(page.context, FB, "i_user")

    def ensure_page_identity(self, page) -> None:
        """Agit en tant que Page `facebook_page_id` (bascule si besoin), sinon WrongAccount."""
        if not self.page_id:
            raise WrongAccount("facebook_page_id n'est pas renseigné dans config.json : publication refusée")
        if not logged_in(page.context, "facebook"):
            raise NotLoggedIn("session Facebook absente : lance `python main.py --login facebook`")
        if self._acting_as(page) == self.page_id:
            return
        self.log.info("Facebook : bascule vers la Page %s.", self.cfg["facebook_page_name"] or self.page_id)
        page.goto(f"{FB}/profile.php?id={self.page_id}", wait_until="domcontentloaded")
        page.wait_for_timeout(5000)
        if "/login" in page.url:
            raise NotLoggedIn("Facebook demande de se reconnecter : `python main.py --login facebook`")
        btn = page.locator('[role="main"]').get_by_role("button", name=SWITCH_TEXT)
        if not btn.count():
            btn = page.get_by_role("button", name=SWITCH_TEXT)
        if not btn.count():
            raise WrongAccount("bouton « Basculer » de la Page introuvable : publication refusée")
        btn.first.click()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            page.wait_for_timeout(1500)
            confirm = page.locator('[role="dialog"]').get_by_role("button", name=SWITCH_TEXT)
            if confirm.count() and confirm.last.is_visible():
                confirm.last.click()
            if self._acting_as(page) == self.page_id:
                return
        raise WrongAccount(f"impossible d'agir en tant que Page {self.page_id} : publication refusée")

    def _is_online(self, page, number: int) -> bool:
        """La vidéo n° `number` apparaît-elle dans les reels de la Page ?"""
        pattern = marker(number)
        for url in (f"{FB}/profile.php?id={self.page_id}&sk=reels_tab", f"{FB}/profile.php?id={self.page_id}"):
            try:
                page.goto(url, wait_until="domcontentloaded")
                for _ in range(4):
                    page.wait_for_timeout(2500)
                    if pattern.search(normalize(page.inner_text("body"))):
                        return True
            except Exception as exc:
                self.log.debug("Lecture de la Page Facebook impossible : %s", exc)
        return False

    def _wait_upload(self, page) -> None:
        """Attend la fin de l'envoi du fichier : « Publier » est cliquable bien avant (vu : 16 %),
        et l'onglet est fermé après la publication, ce qui couperait un envoi en cours."""
        timeout = float(self.cfg["upload_timeout_minutes"]) * 60
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            self._check_game()
            progress = page.get_by_text(UPLOADING)
            values = []
            for i in range(progress.count()):
                try:
                    el = progress.nth(i)
                    if el.is_visible():
                        m = UPLOADING.search(el.inner_text())
                        if m:
                            values.append(int(m.group(2)))
                except Exception:
                    continue
            if not values or min(values) >= 100:
                if last is not None:
                    self.log.info("Facebook : envoi du fichier terminé.")
                return
            if values[0] != last:
                last = values[0]
                self.log.debug("Facebook : envoi %d %%", last)
            page.wait_for_timeout(2000)
        raise FacebookError("l'envoi de la vidéo sur Facebook n'est pas terminé après %d min" % (timeout / 60))

    def _button(self, page, pattern: re.Pattern):
        loc = page.get_by_role("button", name=pattern)
        for i in range(loc.count() - 1, -1, -1):
            el = loc.nth(i)
            try:
                if el.is_visible():
                    return el
            except Exception:
                continue
        return None

    # --- publication -------------------------------------------------------------------
    def publish(self, page, video: Path, caption: str, number: int, submit: bool = True,
                on_submit=None) -> PublishResult:
        """`on_submit()` est appelé juste avant le clic final (l'appelant y note l'envoi en cours)."""
        try:
            self.ensure_page_identity(page)
            self.log.info("Facebook : publication en tant que Page %s (%s).",
                          self.cfg["facebook_page_name"] or "?", self.page_id)
            self._check_game()
            if submit and self._is_online(page, number):
                self.log.warning("La vidéo #%d est déjà sur la Page Facebook : rien n'est republié.", number)
                return PublishResult(True, True, self._screenshot(page, "already-online"))

            page.goto(CREATE_URL, wait_until="domcontentloaded")
            file_input = page.locator('input[type="file"]')
            file_input.first.wait_for(state="attached", timeout=60000)
            if self._acting_as(page) != self.page_id:
                raise WrongAccount("Facebook n'agit plus en tant que Page : publication refusée")
            self.log.info("Upload de %s sur Facebook...", video.name)
            file_input.first.set_input_files(str(video))

            box = page.locator(DESCRIPTION_BOX).first
            box.wait_for(state="visible", timeout=120000)
            page.wait_for_timeout(2000)
            expected = normalize(caption)
            for _ in range(2):
                box.click()
                page.keyboard.press("Control+A")
                page.keyboard.press("Delete")
                type_multiline(page, caption.split("\n"))
                page.keyboard.type(" ")       # referme la liste de suggestions du dernier hashtag
                page.wait_for_timeout(800)
                if normalize(box.inner_text()) == expected:
                    break
            else:
                raise FacebookError(f"description incorrecte sur Facebook : {normalize(box.inner_text())!r}")

            # Étape suivante (paramètres de partage) quand l'upload le permet.
            timeout = float(self.cfg["upload_timeout_minutes"]) * 60
            deadline = time.monotonic() + timeout
            publish_btn = None
            while time.monotonic() < deadline:
                self._check_game()
                publish_btn = self._button(page, PUBLISH_TEXT)
                if publish_btn is not None and publish_btn.get_attribute("aria-disabled") != "true":
                    break
                nxt = self._button(page, NEXT_TEXT)
                if nxt is not None and nxt.get_attribute("aria-disabled") != "true":
                    nxt.click()
                    page.wait_for_timeout(2500)
                    continue
                page.wait_for_timeout(2000)
            else:
                raise FacebookError("bouton « Publier » de Facebook resté inactif")

            # Mention IA, « Booster »... : désactivés. Partage en story : laissé tel quel (désactivé).
            main = page.locator('[role="main"]')
            changed = force_switches_off(page, main if main.count() else page.locator("body"), "Facebook")
            if changed:
                self.log.info("Facebook : %d option(s) désactivée(s).", changed)
            self._wait_upload(page)
            if self._acting_as(page) != self.page_id:
                raise WrongAccount("Facebook n'agit plus en tant que Page : publication refusée")

            if not submit:
                shot = self._screenshot(page, "no-publish")
                self.log.info("--no-publish : arrêt avant le clic sur Publier (capture : %s).", shot)
                return PublishResult(False, False, shot)

            self._check_game()
            self.log.info("Clic sur Publier (Facebook, Page %s)...", self.page_id)
            publish_btn = self._button(page, PUBLISH_TEXT)
            if publish_btn is None:
                raise FacebookError("bouton « Publier » introuvable")
            if on_submit is not None:
                on_submit()
            publish_btn.click()
            confirmed = False
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline:
                if page.get_by_text(PUBLISHED).count():
                    confirmed = True
                    break
                if page.get_by_text(FAILED).count():
                    raise FacebookError("Facebook indique que le reel n'a pas pu être publié")
                if "/reels/create" not in page.url:
                    confirmed = True          # le composer s'est fermé après la publication
                    break
                page.wait_for_timeout(2000)
            shot = self._screenshot(page, "published" if confirmed else "unconfirmed")
            if not confirmed:
                page.wait_for_timeout(30000)
                if self._is_online(page, number):
                    confirmed = True
                else:
                    raise FacebookError(f"publication Facebook non confirmée (capture : {shot})")
            return PublishResult(True, confirmed, shot, f"{FB}/profile.php?id={self.page_id}&sk=reels_tab")
        except Exception:
            self._screenshot(page, "error")
            raise
