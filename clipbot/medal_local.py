"""Source locale : bibliothèque de l'app Medal + scan du dossier de clips.

L'app Medal tient sa bibliothèque dans une base SQLite :
    %APPDATA%\\Medal\\medal-<userId>.db   (table `contents`)
Chaque ligne donne : date (created_at, en secondes), jeu (category_id),
chemin du fichier (video_path) et ID du clip sur Medal.tv (remote_content_id).
Les lignes sans fichier local mais avec un ID en ligne sont les clips
« absents du disque » que l'on ira chercher sur Medal.tv.

La base est copiée dans temp/ avant lecture : on ne touche jamais au fichier
qu'utilise l'app Medal.
"""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from .clips import Clip
from .logs import get_logger

VIDEO_EXTS = {".mp4", ".mkv", ".mov"}
# Types de contenu Medal (champ contentType, aussi présent dans les métadonnées locales) :
# 15 = clip, 21 = vidéo importée, 23 = montage, 29 = CAPTURE D'ÉCRAN. Medal met en ligne
# les captures sous forme de vidéo d'1 s : on ne les publie jamais.
SCREENSHOT_TYPES = {29}
SCREENSHOT_TITLE = re.compile(r"screenshot|capture d'[ée]cran", re.IGNORECASE)
# Encodage des métadonnées : clé, puis un octet dont le quartet haut donne la longueur
# de la valeur écrite en texte (ex. b"contentType#29" : 0x23 -> 2 caractères, "29").
CONTENT_TYPE_IN_BLOB = re.compile(rb"contentType(.)", re.DOTALL)
TITLE_IN_BLOB = re.compile(rb"contentTitle.([ -~]{1,120})")
# MedalTVValorant20261217214349688.mp4  /  ...-trim-1797230512248.mp4
MEDAL_NAME = re.compile(r"^(?P<base>MedalTV.*?(?P<ts>\d{17}))(?:-trim-(?P<trim>\d{10,13}))?$",
                        re.IGNORECASE)
TRIM = re.compile(r"-trim-(\d{10,13})$|-render", re.IGNORECASE)
PATH_IN_BLOB = re.compile(r"[A-Za-z]:(?:\\\\|\\)[^\x00-\x1f\"]*")


def blob_string(blob: bytes, key: bytes) -> str | None:
    """Valeur texte d'une clé des métadonnées Medal.

    Octet de type après la clé : quartet bas 7 = texte, 8 = texte échappé (\\" et \\\\) ;
    quartet haut < 0xC = longueur (octets), 0xC = longueur sur l'octet suivant,
    0xD = longueur sur les deux octets suivants.
    """
    i = blob.find(key)
    if i < 0:
        return None
    j = i + len(key)
    if j >= len(blob):
        return None
    tag = blob[j]
    kind, size = tag & 0x0F, tag >> 4
    if kind not in (7, 8):
        return None
    if size < 0xC:
        n, start = size, j + 1
    elif size == 0xC:
        if j + 1 >= len(blob):
            return None
        n, start = blob[j + 1], j + 2
    elif size == 0xD:
        n, start = int.from_bytes(blob[j + 1:j + 3], "big"), j + 3
    else:
        return None
    raw = blob[start:start + n]
    if len(raw) != n:
        return None
    text = raw.decode("utf-8", "replace")
    if kind == 8:
        text = text.replace('\\"', '"').replace("\\\\", "\\")
    return text


def title_from_blob(meta) -> str | None:
    if meta is None:
        return None
    blob = meta if isinstance(meta, bytes) else str(meta).encode("utf-8", "replace")
    return blob_string(blob, b"contentTitle")


def is_screenshot_blob(meta) -> bool:
    """La ligne de la bibliothèque Medal est-elle une capture d'écran ?"""
    if meta is None:
        return False
    blob = meta if isinstance(meta, bytes) else str(meta).encode("utf-8", "replace")
    m = CONTENT_TYPE_IN_BLOB.search(blob)
    if m:
        size = m.group(1)[0] >> 4
        value = blob[m.end():m.end() + size]
        if value.isdigit() and int(value) in SCREENSHOT_TYPES:
            return True
    t = blob_string(blob, b"contentTitle")
    if t is None:   # format inconnu : lecture approximative du titre
        m = TITLE_IN_BLOB.search(blob)
        t = m.group(1).decode("latin-1") if m else None
    return bool(t and SCREENSHOT_TITLE.search(t))


def _best_title(*candidates: str | None) -> str | None:
    """Premier titre parlant (un montage « Untitled » hérite du titre de l'original)."""
    from .captions import clean_title
    for c in candidates:
        if clean_title(c):
            return c
    return next((c for c in candidates if c), None)


def find_medal_db(appdata: Path, user_id: str | None = None) -> Path | None:
    """Trouve la base Medal du compte (medal-<userId>.db), pas celle du mode invité."""
    if user_id and (appdata / f"medal-{user_id}.db").exists():
        return appdata / f"medal-{user_id}.db"
    dbs = [p for p in appdata.glob("medal-*.db") if "guest" not in p.name.lower()]
    return max(dbs, key=lambda p: p.stat().st_mtime) if dbs else None


def user_id_from_db(db: Path | None) -> str | None:
    m = re.match(r"medal-(\d+)\.db$", db.name) if db else None
    return m.group(1) if m else None


def _copy_db(db: Path, work_dir: Path) -> Path:
    work_dir.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        src = Path(str(db) + suffix)
        if src.exists():
            shutil.copy2(src, work_dir / src.name)
    return work_dir / db.name


def _ts_from_epoch(value) -> datetime | None:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if v > 1e11:  # millisecondes
        v /= 1000
    return datetime.fromtimestamp(v).astimezone()


def _ts_from_name(stem: str) -> datetime | None:
    m = MEDAL_NAME.match(stem)
    if not m:
        return None
    try:
        return datetime.strptime(m.group("ts")[:14], "%Y%m%d%H%M%S").astimezone()
    except ValueError:
        return None


def _moment_from_name(stem: str) -> str | None:
    m = MEDAL_NAME.match(stem)
    return ("file:" + m.group("base").lower()) if m else None


def _is_edit(path: Path) -> bool:
    return bool(TRIM.search(path.stem)) or "edits" in [p.lower() for p in path.parts] \
        or "video-editor" in [p.lower() for p in path.parts]


class MedalLibrary:
    def __init__(self, cfg, work_dir: Path):
        self.cfg = cfg
        self.work_dir = work_dir
        self.log = get_logger()

    # --- dossier de clips --------------------------------------------------
    def clip_folders(self, db_copy: Path | None) -> list[Path]:
        folders: list[Path] = []
        if self.cfg["medal_folder"]:
            folders.append(Path(os.path.expandvars(self.cfg["medal_folder"])))
        if db_copy is not None:
            try:
                con = sqlite3.connect(db_copy)
                row = con.execute("select value from key_values where key='ClipFolder'").fetchone()
                con.close()
                if row:
                    raw = bytes(row[0]) if not isinstance(row[0], str) else row[0].encode()
                    m = PATH_IN_BLOB.search(raw.decode("latin-1"))
                    if m:
                        folders.append(Path(m.group(0).replace("\\\\", "\\")))
            except sqlite3.Error as exc:
                self.log.debug("Lecture de ClipFolder impossible : %s", exc)
        folders += [Path("C:/Medal"), Path(os.path.expandvars(r"%USERPROFILE%\Videos\Medal"))]
        seen, out = set(), []
        for f in folders:
            key = os.path.normcase(str(f))
            if key not in seen and f.is_dir():
                seen.add(key)
                out.append(f)
        return out

    # --- lecture -------------------------------------------------------------
    def collect(self, user_id: str | None = None) -> tuple[list[Clip], str | None]:
        """Renvoie (clips Valorant locaux + en ligne connus, userId Medal détecté)."""
        db = find_medal_db(self.cfg.medal_appdata, user_id)
        detected_uid = user_id_from_db(db)
        clips: list[Clip] = []
        db_copy = None
        work = self.work_dir / "medal_db"
        try:
            if db is None:
                self.log.warning("Base de l'app Medal introuvable dans %s : scan de dossier uniquement.",
                                 self.cfg.medal_appdata)
            else:
                db_copy = _copy_db(db, work)
                clips += self._from_db(db_copy)
            known_paths = {os.path.normcase(str(c.path)) for c in clips if c.path}
            for folder in self.clip_folders(db_copy):
                clips += self._from_folder(folder, known_paths)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        return clips, detected_uid

    def _from_db(self, db_copy: Path) -> list[Clip]:
        cat = self.cfg["medal_category_id"]
        con = sqlite3.connect(db_copy)
        try:
            rows = con.execute(
                "select created_at, video_path, image_path, remote_content_id, local_content_id, parent_id, "
                "metadata from contents where category_id = ?", (cat,)).fetchall()
        finally:
            con.close()

        screenshots = sum(1 for r in rows if is_screenshot_blob(r[6]))
        titles = {r[4]: title_from_blob(r[6]) for r in rows}
        rows = [r[:6] for r in rows if not is_screenshot_blob(r[6])]
        by_local: dict[str, tuple] = {r[4]: r for r in rows}
        clips: list[Clip] = []

        def moment_of(row, depth=0) -> str:
            created, vpath, _img, _rid, lid, parent_id = row
            if parent_id and parent_id in by_local and depth < 5:
                return moment_of(by_local[parent_id], depth + 1)
            if vpath:
                m = _moment_from_name(Path(vpath).stem)
                if m:
                    return m
            return "local:" + lid

        for row in rows:
            created, vpath, image_path, rid, lid, parent_id = row
            if image_path and not vpath:
                continue  # capture d'écran
            path = Path(vpath) if vpath else None
            exists = bool(path and path.suffix.lower() in VIDEO_EXTS and path.exists())
            if not exists and not rid:
                continue  # fichier supprimé et jamais mis en ligne : rien à récupérer
            stem = path.stem if path else ""
            recorded = _ts_from_name(stem) if stem else None
            if recorded is None and parent_id in by_local and by_local[parent_id][1]:
                recorded = _ts_from_name(Path(by_local[parent_id][1]).stem)
            recorded = recorded or _ts_from_epoch(created)
            if recorded is None:
                continue
            is_edit = bool(path and _is_edit(path)) or bool(parent_id)
            key = f"medal:{rid}" if rid else f"local:{lid}"
            clips.append(Clip(
                key=key, recorded_at=recorded,
                source="local" if exists else "online",
                moment=moment_of(row),
                path=path if exists else None,
                remote_id=rid, local_id=lid, is_edit=is_edit,
                edited_at=float(created or 0),
                title=_best_title(titles.get(lid), titles.get(parent_id) if parent_id else None),
            ))
        n_local = sum(c.source == "local" for c in clips)
        self.log.info("Bibliothèque Medal : %d clips Valorant sur le disque, %d uniquement en ligne "
                      "(%d captures d'écran ignorées).", n_local, len(clips) - n_local, screenshots)
        return clips

    def _from_folder(self, folder: Path, known_paths: set[str]) -> list[Clip]:
        keyword = self.cfg["game_keyword"].lower()
        clips: list[Clip] = []
        for path in folder.rglob("*"):
            if path.suffix.lower() not in VIDEO_EXTS or keyword not in str(path).lower():
                continue
            if os.path.normcase(str(path)) in known_paths:
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            recorded = _ts_from_name(path.stem) or datetime.fromtimestamp(
                min(st.st_ctime, st.st_mtime)).astimezone()
            trim = re.search(r"-trim-(\d{10,13})$", path.stem)
            clips.append(Clip(
                key="file:" + path.stem.lower(), recorded_at=recorded, source="local",
                moment=_moment_from_name(path.stem) or "file:" + path.stem.lower(),
                path=path, is_edit=_is_edit(path),
                edited_at=float(trim.group(1)) / (1000 if len(trim.group(1)) > 10 else 1) if trim else st.st_mtime,
            ))
        if clips:
            self.log.info("Dossier %s : %d clip(s) Valorant hors bibliothèque Medal.", folder, len(clips))
        return clips
