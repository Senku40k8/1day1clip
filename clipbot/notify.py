"""Notifications : petite fenêtre en bas à droite de l'écran.

Elle ne passe PAS par le centre de notifications de Windows (souvent désactivé) :
c'est une fenêtre du script lui-même, lancée dans un processus séparé pour que la
publication se termine sans l'attendre. Elle s'affiche :
  - seulement quand Valorant est fermé (jamais par-dessus une partie),
  - quand la session est déverrouillée et que tu utilises le PC,
  - sans prendre le focus (ta saisie en cours n'est pas interrompue),
puis disparaît au bout de 20 s (clic pour fermer).

Test : python -m clipbot.notify --test
"""

from __future__ import annotations

import ctypes
import json
import subprocess
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
CREATE_NO_WINDOW = 0x08000000
COLORS = {"success": "#2ecc71", "info": "#3d8bfd", "warning": "#f5a623", "error": "#ff5252"}
MAX_WAIT_HOURS = 12
SHOW_SECONDS = 20


# --- côté script principal --------------------------------------------------------
def _pythonw() -> str:
    exe = Path(sys.executable)
    candidate = exe.with_name("pythonw.exe")
    return str(candidate if candidate.exists() else exe)


def send(cfg, title: str, lines: list[str], level: str = "info") -> bool:
    """Programme l'affichage d'une notification (processus détaché). Ne bloque pas."""
    if not cfg["notifications"] or not lines:
        return False
    folder = cfg.path_of("temp_dir") / "notify"
    folder.mkdir(parents=True, exist_ok=True)
    payload = {"title": title, "lines": lines, "level": level, "created": time.time(),
               "game_processes": list(cfg["game_processes"])}
    path = folder / f"{time.time_ns()}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    cmd = [_pythonw(), "-m", "clipbot.notify", str(path)]
    base = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
    for flags in (base | CREATE_BREAKAWAY_FROM_JOB, base):
        try:
            subprocess.Popen(cmd, cwd=str(PROJECT_ROOT), creationflags=flags, close_fds=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except OSError:
            continue
    return False


# --- processus d'affichage ------------------------------------------------------------
class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long),
                ("bottom", ctypes.c_long)]


def idle_seconds() -> float:
    info = _LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(info)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return 0.0
    return ((ctypes.windll.kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000.0


def user_ready(game_processes) -> bool:
    """Session déverrouillée, Valorant fermé, et quelqu'un utilise le PC."""
    import psutil
    games = {g.lower() for g in game_processes}
    for proc in psutil.process_iter(["name"]):
        name = (proc.info.get("name") or "").lower()
        if name == "logonui.exe" or name in games:
            return False
    return idle_seconds() < 120


def work_area() -> tuple[int, int, int, int]:
    rect = _RECT()
    ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)   # SPI_GETWORKAREA
    return rect.left, rect.top, rect.right, rect.bottom


def show(title: str, lines: list[str], level: str = "info", seconds: float = SHOW_SECONDS) -> None:
    import tkinter as tk
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass
    user32 = ctypes.windll.user32
    previous = user32.GetForegroundWindow()

    root = tk.Tk()
    root.withdraw()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    scale = root.winfo_fpixels("1i") / 96.0
    px = lambda v: int(round(v * scale))   # noqa: E731
    bg, fg, muted = "#1e1f22", "#f2f2f2", "#b5b8bd"
    frame = tk.Frame(root, bg=bg, highlightthickness=1, highlightbackground="#3a3c40")
    frame.pack(fill="both", expand=True)
    tk.Frame(frame, bg=COLORS.get(level, COLORS["info"]), width=px(5)).pack(side="left", fill="y")
    body = tk.Frame(frame, bg=bg, padx=px(14), pady=px(10))
    body.pack(side="left", fill="both", expand=True)
    tk.Label(body, text=title, bg=bg, fg=fg, font=("Segoe UI Semibold", 11), anchor="w").pack(fill="x")
    for line in lines[:8]:
        tk.Label(body, text=line, bg=bg, fg=muted, font=("Segoe UI", 10), anchor="w", justify="left",
                 wraplength=px(380)).pack(fill="x", pady=(px(2), 0))
    tk.Label(body, text="clic pour fermer", bg=bg, fg="#6f737a", font=("Segoe UI", 8), anchor="e").pack(fill="x")

    root.update_idletasks()
    width, height = max(px(320), frame.winfo_reqwidth()), frame.winfo_reqheight()
    left, top, right, bottom = work_area()
    margin = px(16)
    root.geometry(f"{width}x{height}+{right - width - margin}+{bottom - height - margin}")
    # Fenêtre outil, toujours au premier plan, qui ne prend jamais le focus.
    root.update_idletasks()
    hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
    style = user32.GetWindowLongW(hwnd, -20)
    user32.SetWindowLongW(hwnd, -20, style | 0x08000000 | 0x00000080 | 0x00000008)
    root.attributes("-alpha", 0.0)
    root.deiconify()
    if previous and user32.GetForegroundWindow() != previous:
        user32.SetForegroundWindow(previous)

    def close(_event=None):
        try:
            root.destroy()
        except Exception:
            pass

    def fade(step=0):
        if step <= 10:
            root.attributes("-alpha", step / 10 * 0.96)
            root.after(25, fade, step + 1)

    for widget in [root, frame, body, *body.winfo_children()]:
        widget.bind("<Button-1>", close)
    root.after(10, fade)
    root.after(int(seconds * 1000), close)
    root.mainloop()


def _run(path: Path) -> None:
    import msvcrt
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    deadline = time.time() + MAX_WAIT_HOURS * 3600
    while time.time() < deadline and not user_ready(payload.get("game_processes", [])):
        time.sleep(15)
    if time.time() >= deadline:
        path.unlink(missing_ok=True)
        return
    # Une notification à la fois (plusieurs exécutions peuvent en avoir laissé).
    lock = open(path.parent / ".lock", "a+")
    try:
        while True:
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                time.sleep(2)
        age_min = (time.time() - float(payload.get("created", time.time()))) / 60
        lines = list(payload.get("lines", []))
        if age_min >= 5:
            lines.append(f"(il y a {age_min:.0f} min)" if age_min < 120 else f"(il y a {age_min / 60:.0f} h)")
        show(payload.get("title", "1 day 1 clip"), lines, payload.get("level", "info"))
    finally:
        try:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        lock.close()
        path.unlink(missing_ok=True)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--test":
        show("1 day 1 clip", ["✓ #4 publié sur TikTok, YouTube, Instagram et Facebook",
                              "Test de notification : tout fonctionne."], "success", 8)
    elif len(sys.argv) > 1:
        _run(Path(sys.argv[1]))
