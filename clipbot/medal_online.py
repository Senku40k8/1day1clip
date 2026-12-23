"""Source en ligne : Medal.tv.

- `https://medal.tv/api/content/<id>` (public, sans connexion) donne les métadonnées
  d'un clip et ses liens MP4 (contentUrl1080p, contentUrl, ...).
- La page profil (https://medal.tv/u/<pseudo>) contient l'ID numérique du compte,
  utilisé pour choisir la bonne base Medal locale et vérifier l'auteur des clips.

Note : l'ancienne API développeur (developers.medal.tv/v1) refuse désormais toutes
les clés et le listing des clips d'un profil exige une session Medal. La liste des
clips en ligne vient donc de la bibliothèque locale de l'app Medal, qui connaît
l'ID en ligne de chaque clip que tu as publié.
"""

from __future__ import annotations

import re
from pathlib import Path

import requests

from .logs import get_logger

API_CONTENT = "https://medal.tv/api/content/{id}"
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
URL_FIELDS = ("contentUrl1080p", "contentUrl", "contentUrl720p", "contentUrl480p")


class ClipUnavailable(Exception):
    """Le clip n'existe plus, est privé, ou n'est pas un clip Valorant : on le saute."""


class MedalUnreachable(Exception):
    """Erreur réseau temporaire : on réessaiera à la prochaine exécution."""


class MedalOnline:
    def __init__(self, cfg, timeout: float = 30):
        self.cfg = cfg
        self.timeout = timeout
        self.log = get_logger()
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json"})

    # --- profil ----------------------------------------------------------------
    def resolve_user_id(self, profile_url: str) -> str | None:
        """https://medal.tv/users/123 ou https://medal.tv/u/pseudo -> "123"."""
        if not profile_url:
            return None
        m = re.search(r"medal\.tv/users/(\d+)", profile_url)
        if m:
            return m.group(1)
        try:
            r = self.session.get(profile_url, headers={"Accept": "text/html"}, timeout=self.timeout)
            r.raise_for_status()
        except requests.RequestException as exc:
            self.log.warning("Profil Medal injoignable (%s) : %s", profile_url, exc)
            return None
        m = re.search(r'profileId\\?"\s*:\s*\\?"?(\d+)', r.text)
        return m.group(1) if m else None

    # --- clip ------------------------------------------------------------------
    def content(self, content_id: str) -> dict:
        try:
            r = self.session.get(API_CONTENT.format(id=content_id), timeout=self.timeout)
        except requests.RequestException as exc:
            raise MedalUnreachable(str(exc)) from exc
        if r.status_code in (401, 403, 404, 410):
            raise ClipUnavailable(f"Medal répond {r.status_code} (clip supprimé ou privé)")
        if r.status_code != 200:
            raise MedalUnreachable(f"Medal répond {r.status_code}")
        try:
            return r.json()
        except ValueError as exc:
            raise MedalUnreachable("réponse Medal illisible") from exc

    def video_url(self, info: dict, expected_user: str | None = None) -> str:
        from .medal_local import SCREENSHOT_TITLE, SCREENSHOT_TYPES
        if info.get("contentType") in SCREENSHOT_TYPES or SCREENSHOT_TITLE.search(str(info.get("contentTitle") or "")):
            raise ClipUnavailable("capture d'écran Medal, pas une vidéo")
        if info.get("categoryId") and info["categoryId"] != self.cfg["medal_category_id"]:
            raise ClipUnavailable(f"ce n'est pas un clip Valorant (catégorie {info['categoryId']})")
        poster = str((info.get("poster") or {}).get("userId") or "")
        if expected_user and poster and poster != str(expected_user):
            raise ClipUnavailable("clip publié par un autre compte Medal")
        for field in URL_FIELDS:
            url = info.get(field)
            if isinstance(url, str) and url.startswith("http") and "privacy-protected" not in url:
                return url
        raise ClipUnavailable("aucun fichier vidéo téléchargeable (clip privé ?)")

    def download(self, content_id: str, dest: Path, guard, expected_user: str | None = None) -> Path:
        """Télécharge le clip en meilleure qualité dans `dest` (fichier .part puis renommé)."""
        info = self.content(content_id)
        url = self.video_url(info, expected_user)
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_suffix(dest.suffix + ".part")
        self.log.info("Téléchargement depuis Medal.tv : %s", info.get("contentTitle") or content_id)
        try:
            with self.session.get(url, stream=True, timeout=self.timeout,
                                  headers={"Accept": "*/*"}) as r:
                if r.status_code in (403, 404, 410):
                    raise ClipUnavailable(f"fichier vidéo indisponible ({r.status_code})")
                r.raise_for_status()
                with part.open("wb") as fh:
                    for chunk in r.iter_content(chunk_size=1 << 20):
                        guard.check()
                        fh.write(chunk)
        except requests.RequestException as exc:
            part.unlink(missing_ok=True)
            raise MedalUnreachable(str(exc)) from exc
        except BaseException:
            part.unlink(missing_ok=True)
            raise
        part.replace(dest)
        return dest
