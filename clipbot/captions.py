"""Textes publiés : accroche (titre Medal), légendes par plateforme, titre YouTube.

- Le numéro est écrit « #N » avec un caractère invisible (U+2060, gluon de mots)
  entre « # » et le chiffre : il s'affiche comme « #4 » mais n'est PAS un hashtag
  (aucune plateforme ne le transforme en lien et il ne compte pas dans la limite).
- 5 hashtags au maximum (TikTok et Instagram n'en prennent plus en compte davantage).
- Accroche : le titre donné au clip dans Medal, s'il est parlant (« Clean quadra
  yoru »), jamais « Untitled », un nom de fichier Medal ou une lettre seule.
"""

from __future__ import annotations

import re
import unicodedata

WORD_JOINER = "\u2060"
BLANK_LINE = "\u2800"          # « ligne vide » que les plateformes ne suppriment pas
INVISIBLE = re.compile("[\u200b-\u200d\u2060\ufeff]")
MAX_HASHTAGS = 5
TITLE_MAX_CHARS = 60

VIDEO_EXT = re.compile(r"\.(mp4|mkv|mov|webm|avi)$", re.IGNORECASE)
GENERIC_TITLE = re.compile(
    r"^(untitled( screenshot| clip)?|clip|video|vidéo|medal( ?tv)?.*|valorant( - .*)?|"
    r".*screenshot.*|capture d'?[ée]cran.*|new clip|\d+)$", re.IGNORECASE)


def number_tag(n: int) -> str:
    """« #4 » qui n'est pas un hashtag."""
    return f"#{WORD_JOINER}{n}"


def defuse(text: str) -> str:
    """Neutralise les # et @ d'un titre (pas de hashtag ni de mention involontaire)."""
    return re.sub(r"([#@])(?=\w)", lambda m: m.group(1) + WORD_JOINER, text)


def clean_title(raw: str | None) -> str | None:
    """Titre Medal utilisable comme accroche, ou None s'il n'apporte rien."""
    if not raw:
        return None
    text = unicodedata.normalize("NFC", str(raw))
    text = "".join(ch for ch in text if unicodedata.category(ch)[0] != "C" or ch == " ")
    text = re.sub(r"\s+", " ", text).strip().strip('"').strip()
    text = VIDEO_EXT.sub("", text).strip()
    if text.lower().startswith("medaltv"):
        return None
    letters = sum(ch.isalnum() for ch in text)
    if letters < 3 or GENERIC_TITLE.match(text):
        return None
    if len(text) > TITLE_MAX_CHARS:
        text = text[:TITLE_MAX_CHARS - 1].rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"
    return text


def burnable(text: str) -> str:
    """Version affichable par FFmpeg (police Windows) : sans emoji ni symboles exotiques."""
    out = []
    for ch in text:
        cat = unicodedata.category(ch)
        if ord(ch) > 0xFFFF or cat in ("So", "Cs", "Co") or 0xFE00 <= ord(ch) <= 0xFE0F:
            continue
        out.append(ch)
    return re.sub(r"\s+", " ", "".join(out)).strip()


def first_line(n: int, title: str | None) -> str:
    line = f"1 day 1 clip {number_tag(n)}"
    if title:
        line += f" – {defuse(title)}"
    return line


def hashtag_line(tags) -> str:
    clean = []
    for tag in tags:
        tag = str(tag).strip()
        if not tag:
            continue
        tag = "#" + tag.lstrip("#")
        if re.fullmatch(r"#\w+", tag) and tag.lower() not in (t.lower() for t in clean):
            clean.append(tag)
    return " ".join(clean[:MAX_HASHTAGS])


def caption(n: int, title: str | None, tags, blank_lines: int = 4) -> str:
    """Légende TikTok / Instagram / Facebook : 1re ligne visible, hashtags cachés plus bas."""
    return first_line(n, title) + "\n" + (BLANK_LINE + "\n") * blank_lines + hashtag_line(tags)


def _no_angle_brackets(text: str) -> str:
    """YouTube refuse « < » et « > » dans les titres et descriptions."""
    return text.replace("<", "‹").replace(">", "›")


def youtube_title(n: int, title: str | None) -> str:
    """Titre YouTube (100 caractères max, sans < ni >)."""
    text = _no_angle_brackets(first_line(n, title))
    return text if len(text) <= 100 else text[:99] + "…"


def youtube_description(n: int, title: str | None, tags) -> str:
    lines = []
    if title:
        lines.append(_no_angle_brackets(defuse(title)))
    lines.append(f"Clip Valorant {number_tag(n)} : un clip par jour, tous les jours.")
    lines.append("")
    lines.append(hashtag_line(tags))
    return "\n".join(lines)


def normalize(text: str) -> str:
    """Comparaison de textes saisis : espaces unifiés, caractères invisibles retirés."""
    text = INVISIBLE.sub("", (text or "").replace("\u00a0", " "))
    return re.sub(r"\s+", " ", text).strip()


def marker(n: int) -> re.Pattern:
    """Retrouve « 1 day 1 clip #N » (anciennes et nouvelles légendes) dans un texte normalisé."""
    return re.compile(r"1 day 1 clip #" + str(n) + r"(?!\d)")
