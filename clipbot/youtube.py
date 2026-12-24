"""Publication de Shorts via YouTube Studio (site web piloté par Playwright).

Étapes : vérification de la chaîne (youtube_channel_id), anti-doublon (liste des
Shorts), upload, titre + description, « pas conçue pour les enfants », case
« Publier dans le flux Abonnements » DÉCOCHÉE, visibilité Publique, Publier.
Une vidéo verticale de moins de 3 minutes devient automatiquement un Short.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from .browser import (NotLoggedIn, PublishError, PublishResult, WrongAccount, clear_and_type, logged_in,
                      screenshot)
from .captions import marker, normalize
from .logs import get_logger

STUDIO = "https://studio.youtube.com/"
DIALOG = "ytcp-uploads-dialog"
TITLE_BOX = "#title-textarea #textbox"
DESCRIPTION_BOX = "#description-textarea #textbox"
NOT_FOR_KIDS = 'tp-yt-paper-radio-button[name="VIDEO_MADE_FOR_KIDS_NOT_MFK"]'
NOT_ALTERED = 'tp-yt-paper-radio-button[name="VIDEO_HAS_ALTERED_CONTENT_NO"]'
NOTIFY_SUBSCRIBERS = "ytcp-checkbox-lit#notify-subscribers"
VISIBILITY = 'tp-yt-paper-radio-button[name="{}"]'
UPLOAD_DONE = re.compile(r"(Mise en ligne terminée|Importation terminée|Upload complete|"
                         r"Traitement|Processing|Vérifications|Checks)", re.IGNORECASE)
UPLOAD_FAILED = re.compile(r"(Échec de l'importation|Échec de la mise en ligne|Upload failed|"
                           r"limite quotidienne|daily upload limit)", re.IGNORECASE)
PUBLISHED = re.compile(r"(Vidéo publiée|Short publié|Video published|Short published|"
                       r"Traitement toujours en cours|Still processing|"
                       # publication acceptée, en attente de la version SD : « Traitement de la vidéo »
                       r"pour que la vidéo soit publique|for your video to be public)", re.IGNORECASE)
CHANNEL_IN_URL = re.compile(r"/channel/(UC[\w-]{20,})")
# Clic sur Publier pendant cette vérification : « Votre contenu est toujours en cours de vérification »
PUBLISH_ANYWAY = re.compile(r"^\s*(Publier quand même|Publish anyway)\s*$", re.IGNORECASE)


class YouTubeError(PublishError):
    pass


class YouTubeUploader:
    name = "YouTube"

    def __init__(self, cfg, logs_dir: Path, guard=None):
        self.cfg = cfg
        self.logs_dir = logs_dir
        self.guard = guard
        self.log = get_logger()

    def _check_game(self) -> None:
        if self.guard is not None:
            self.guard.check()

    def _screenshot(self, page, name: str) -> Path | None:
        return screenshot(page, self.logs_dir, "youtube-" + name)

    # --- compte ------------------------------------------------------------------
    def _open_studio(self, page) -> str:
        """Ouvre Studio et renvoie l'URL de base de la chaîne vérifiée."""
        if not logged_in(page.context, "youtube"):
            raise NotLoggedIn("session YouTube absente : lance `python main.py --login youtube`")
        page.goto(STUDIO, wait_until="domcontentloaded")
        deadline = time.monotonic() + 45
        channel = None
        while time.monotonic() < deadline:
            if "accounts.google.com" in page.url:
                raise NotLoggedIn("YouTube demande de se reconnecter : `python main.py --login youtube`")
            m = CHANNEL_IN_URL.search(page.url)
            if m:
                channel = m.group(1)
                break
            page.wait_for_timeout(1000)
        if not channel:
            raise YouTubeError(f"chaîne YouTube introuvable dans Studio ({page.url})")
        expected = self.cfg["youtube_channel_id"]
        if not expected:
            raise WrongAccount("youtube_channel_id n'est pas renseigné dans config.json : publication refusée "
                               f"(chaîne active : {channel})")
        if channel != expected:
            raise WrongAccount(f"chaîne YouTube active {channel} au lieu de {expected} : publication refusée")
        return f"https://studio.youtube.com/channel/{channel}"

    def _open_list(self, page, base: str, tab: str = "short") -> None:
        """Ouvre la liste « Contenu » de Studio sur l'onglet Shorts (short) ou Vidéos (upload)."""
        page.goto(f"{base}/videos/{tab}", wait_until="domcontentloaded")
        page.wait_for_timeout(5000)
        if f"/videos/{tab}" in page.url:
            return
        # Studio renvoie parfois au tableau de bord : menu « Contenu » puis l'onglet voulu
        page.locator("#menu-item-1").first.click()
        page.wait_for_timeout(4000)
        button = page.locator("#video-list-shorts-tab" if tab == "short" else "#video-list-uploads-tab")
        if button.count():
            button.first.click()
            page.wait_for_timeout(4000)

    @staticmethod
    def _wait_rows(page, seconds: float = 30) -> int:
        """Attend que la liste soit chargée ; renvoie le nombre de lignes (0 = liste vide).

        Lève YouTubeError si la liste ne se charge pas : sans elle, l'anti-doublon serait aveugle.
        """
        deadline = time.monotonic() + seconds
        while True:
            rows = page.locator("ytcp-video-row")
            if rows.count():
                page.wait_for_timeout(1000)          # laisser les lignes suivantes s'afficher
                return rows.count()
            if page.get_by_text(re.compile(r"Aucun contenu|No content", re.IGNORECASE)).count():
                return 0
            if time.monotonic() > deadline:
                raise YouTubeError("liste des contenus YouTube Studio non chargée")
            page.wait_for_timeout(1500)

    def _shorts_titles(self, page, base: str) -> str:
        """Texte de la liste des Shorts de la chaîne (titres), pour l'anti-doublon."""
        self._open_list(page, base, "short")
        count = self._wait_rows(page)
        rows = page.locator("ytcp-video-row")
        texts = [rows.nth(i).inner_text() for i in range(min(count, 50))]
        # un brouillon (upload interrompu) n'est pas une vidéo publiée
        return normalize(" | ".join(t for t in texts if not re.search(r"\b(Brouillon|Draft)\b", t)))

    def _is_online(self, page, base: str, number: int) -> bool:
        text = self._shorts_titles(page, base)
        return bool(marker(number).search(text))

    # --- formulaire --------------------------------------------------------------------
    def _radio(self, page, selector: str, label: str, required: bool = True) -> None:
        radio = page.locator(f"{DIALOG} {selector}")
        if not radio.count():
            if required:
                raise YouTubeError(f"option « {label} » introuvable dans le formulaire YouTube")
            return
        radio.first.scroll_into_view_if_needed()
        radio.first.click()
        page.wait_for_timeout(400)
        if radio.first.get_attribute("aria-checked") != "true" and required:
            raise YouTubeError(f"impossible de sélectionner « {label} »")

    def _set_text(self, page, selector: str, text: str, label: str) -> None:
        box = page.locator(f"{DIALOG} {selector}").first
        box.wait_for(state="visible", timeout=60000)
        expected = normalize(text)
        for _ in range(2):
            clear_and_type(page, box, text)
            if normalize(box.inner_text()) == expected:
                return
        raise YouTubeError(f"{label} incorrect(e) dans le formulaire : {normalize(box.inner_text())!r}")

    def _uncheck_subscriptions_feed(self, page) -> None:
        """Décoche « Publier dans le flux Abonnements et informer les abonnés »."""
        toggle = page.locator(f"{DIALOG} #toggle-button")
        box = page.locator(f"{DIALOG} {NOTIFY_SUBSCRIBERS}")
        if not box.count() and toggle.count():
            toggle.first.click()          # « Plus » : paramètres avancés
            page.wait_for_timeout(1500)
        if not box.count():
            raise YouTubeError("case « Publier dans le flux Abonnements » introuvable")
        checkbox = box.first.locator("#checkbox")
        # le conteneur intercepte les clics destinés à #checkbox : c'est lui qu'on clique
        container = box.first.locator("#checkbox-container")
        target = container.first if container.count() else box.first
        want = "true" if self.cfg["youtube_notify_subscribers"] else "false"
        for _ in range(3):
            if checkbox.first.get_attribute("aria-checked") == want:
                self.log.info("YouTube : « Publier dans le flux Abonnements » %s.",
                              "cochée" if want == "true" else "décochée")
                return
            box.first.scroll_into_view_if_needed()
            target.click()
            page.wait_for_timeout(800)
        raise YouTubeError("impossible de régler « Publier dans le flux Abonnements »")

    def _go_to_visibility(self, page) -> None:
        target = page.locator(f"{DIALOG} " + VISIBILITY.format("PUBLIC"))
        for _ in range(5):
            if target.count() and target.first.is_visible():
                return
            nxt = page.locator(f"{DIALOG} #next-button")
            nxt.first.click()
            page.wait_for_timeout(2500)
        if not (target.count() and target.first.is_visible()):
            raise YouTubeError("étape « Visibilité » introuvable")

    @staticmethod
    def _status_text(page) -> str:
        """Texte d'état en bas du formulaire (envoi, traitement, vérifications)."""
        for sel in (f"{DIALOG} .progress-label", f"{DIALOG} ytcp-video-upload-progress"):
            loc = page.locator(sel)
            try:
                if loc.count():
                    return loc.first.inner_text()
            except Exception:
                continue
        return ""

    def _publish_anyway(self, page) -> bool:
        """Clique « Publier quand même » si YouTube vérifie encore les droits d'auteur au moment de
        publier (« Votre contenu est toujours en cours de vérification ») : comme pour TikTok, on publie
        sans attendre la fin de la vérification."""
        for loc in (page.get_by_role("button", name=PUBLISH_ANYWAY), page.get_by_text(PUBLISH_ANYWAY)):
            try:
                for i in range(loc.count()):
                    if loc.nth(i).is_visible():
                        self.log.info("YouTube : vérifications encore en cours, clic sur « Publier quand même ».")
                        loc.nth(i).click()
                        return True
            except Exception:
                continue
        return False

    def _wait_upload(self, page) -> None:
        """Attend la fin de l'envoi du fichier (le traitement continue après la publication)."""
        timeout = float(self.cfg["upload_timeout_minutes"]) * 60
        deadline = time.monotonic() + timeout
        done = page.locator(f"{DIALOG} #done-button")
        while time.monotonic() < deadline:
            self._check_game()
            status = self._status_text(page)
            if UPLOAD_FAILED.search(status):
                raise YouTubeError(f"YouTube refuse l'upload : {normalize(status)}")
            uploading = page.locator(f"{DIALOG} #uploading-badge")
            badge = uploading.first.get_attribute("aria-label") if uploading.count() else ""
            finished = bool(re.search(r"terminée|complete", badge or "", re.IGNORECASE)) or (
                UPLOAD_DONE.search(status) and not re.search(r"\d+\s?%", status))
            if finished and done.count() and done.first.get_attribute("aria-disabled") != "true":
                return
            page.wait_for_timeout(2000)
        raise YouTubeError("l'upload YouTube n'est pas terminé après %d min" % (timeout / 60))

    def _video_url(self, page) -> str | None:
        link = page.locator(f"{DIALOG} a#video-link, {DIALOG} .video-url-fadeable a")
        try:
            href = link.first.get_attribute("href") if link.count() else None
        except Exception:
            href = None
        return href

    @staticmethod
    def _hover_row(page, row) -> None:
        """Survole une ligne de la liste (le lien et le menu n'apparaissent qu'au survol).

        Les infobulles et l'en-tête collant des onglets interceptent parfois le pointeur :
        on éloigne la souris, on centre la ligne, puis on la survole (forcé en dernier recours).
        """
        page.mouse.move(2, 2)
        row.evaluate("el => el.scrollIntoView({block: 'center'})")
        page.wait_for_timeout(300)
        try:
            row.hover(timeout=5000)
        except Exception:
            row.hover(force=True, timeout=5000)
        page.wait_for_timeout(600)

    def _delete_draft(self, page, base: str, video_id: str) -> bool:
        """Supprime le brouillon privé `video_id` (et lui seul) ; True si c'est fait."""
        exact_id = re.compile(r"(?<![\w-])" + re.escape(video_id) + r"(?![\w-])")
        tabs = ("short", "upload")    # pas encore traité, il peut être rangé dans « Vidéos »
        try:
            # le brouillon met parfois un moment à apparaître dans la liste : 3 passages
            for tab in tabs * 3:
                self._open_list(page, base, tab)
                self._wait_rows(page)
                rows = page.locator("ytcp-video-row").filter(has_text=re.compile(r"\b(Brouillon|Draft)\b"))
                for i in range(rows.count()):
                    row = rows.nth(i)
                    self._hover_row(page, row)
                    anchor = row.locator("a#anchor-watch-on-yt")
                    href = (anchor.first.get_attribute("href") or "") if anchor.count() else ""
                    if not exact_id.search(href):
                        continue
                    row.locator('ytcp-icon-button[aria-label="Options"]').first.click()
                    page.wait_for_timeout(1000)
                    page.get_by_text(re.compile(r"^\s*(Supprimer définitivement|Delete forever)\s*$")).first.click()
                    page.wait_for_timeout(1200)
                    page.get_by_text(re.compile(r"^\s*(Je comprends|I understand)")).first.click()
                    page.wait_for_timeout(500)
                    page.get_by_role("button", name=re.compile(r"^(Supprimer|Delete)")).last.click()
                    done = page.get_by_text(re.compile(r"a bien été supprimée|Video (has been )?deleted",
                                                       re.IGNORECASE))
                    for _ in range(20):
                        if done.count():
                            self.log.info("Brouillon YouTube supprimé (%s).", video_id)
                            return True
                        page.wait_for_timeout(500)
                    self.log.warning("Suppression du brouillon YouTube %s non confirmée : vérifie dans Studio.",
                                     video_id)
                    return False
            self.log.warning("Brouillon YouTube %s introuvable : supprime-le dans Studio si besoin.", video_id)
        except Exception as exc:
            self.log.warning("Suppression du brouillon YouTube %s impossible (%s) : "
                             "supprime-le dans Studio.", video_id, exc)
        return False

    def _abandon(self, page, base: str, url: str | None) -> None:
        """Ferme le formulaire d'upload et supprime le brouillon privé qu'il a créé."""
        url = url or self._video_url(page)
        try:
            close = page.locator(f"{DIALOG} #ytcp-uploads-dialog-close-button, {DIALOG} #close-button")
            if close.count() and close.first.is_visible():
                close.first.click()
                page.wait_for_timeout(2000)
        except Exception:
            pass
        m = re.search(r"(?:shorts/|youtu\.be/|[?&]v=)([\w-]{6,})", url or "")
        video_id = m.group(1) if m else None
        if video_id:
            self._delete_draft(page, base, video_id)
        else:
            self.log.warning("Identifiant du brouillon YouTube inconnu : vérifie les brouillons dans Studio.")

    # --- publication -------------------------------------------------------------------
    def publish(self, page, video: Path, title: str, description: str, number: int,
                submit: bool = True, on_submit=None) -> PublishResult:
        """`on_submit()` est appelé juste avant le clic final (l'appelant y note l'envoi en cours)."""
        base = None
        draft = False        # le choix du fichier crée aussitôt un brouillon privé
        clicked = False      # après le clic sur Publier, plus jamais de suppression
        url = None
        try:
            base = self._open_studio(page)
            self._check_game()
            if self._is_online(page, base, number):
                self.log.warning("La vidéo #%d est déjà sur YouTube : rien n'est republié.", number)
                return PublishResult(True, True, self._screenshot(page, "already-online"))

            page.goto(base + "/videos/upload?d=ud", wait_until="domcontentloaded")
            file_input = page.locator('input[type="file"]')
            file_input.first.wait_for(state="attached", timeout=60000)
            self.log.info("Upload de %s sur YouTube...", video.name)
            file_input.first.set_input_files(str(video))
            draft = True
            page.locator(f"{DIALOG} {TITLE_BOX}").first.wait_for(state="visible", timeout=120000)
            page.wait_for_timeout(2000)
            url = self._video_url(page)

            self._set_text(page, TITLE_BOX, title, "titre")
            self._set_text(page, DESCRIPTION_BOX, description, "description")
            self._radio(page, NOT_FOR_KIDS, "Non, elle n'est pas conçue pour les enfants")
            self._uncheck_subscriptions_feed(page)
            self._radio(page, NOT_ALTERED, "Contenu modifié : Non", required=False)
            url = self._video_url(page) or url
            self._go_to_visibility(page)
            self._radio(page, VISIBILITY.format("PUBLIC"), "Publique")
            self._wait_upload(page)
            url = self._video_url(page) or url

            if not submit:
                shot = self._screenshot(page, "no-publish")
                self.log.info("--no-publish : arrêt avant le clic sur Publier (capture : %s).", shot)
                draft = False
                self._abandon(page, base, url)
                return PublishResult(False, False, shot, url)

            self._check_game()
            done = page.locator(f"{DIALOG} #done-button").first
            self.log.info("Clic sur Publier (YouTube)...")
            if on_submit is not None:
                on_submit()
            clicked = True
            done.click()
            confirmed = False
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                if page.get_by_text(PUBLISHED).count():
                    confirmed = True
                    break
                if self._publish_anyway(page):
                    page.wait_for_timeout(2000)
                    continue
                page.wait_for_timeout(1500)
            shot = self._screenshot(page, "published" if confirmed else "unconfirmed")
            for sel in ("ytcp-video-share-dialog #close-button", "ytcp-uploads-still-processing-dialog #close-button",
                        "#close-button"):
                btn = page.locator(sel)
                if btn.count() and btn.first.is_visible():
                    btn.first.click()
                    break
            if not confirmed:
                if self._is_online(page, base, number):
                    confirmed = True
                else:
                    raise YouTubeError(f"publication YouTube non confirmée (capture : {shot})")
            return PublishResult(True, confirmed, shot, url)
        except Exception:
            try:
                self._screenshot(page, "error")
                if draft and not clicked and base:
                    # échec avant Publier : ne pas laisser de brouillon privé sur la chaîne
                    self._abandon(page, base, url)
            except Exception:
                pass
            raise
