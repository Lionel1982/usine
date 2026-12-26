"""Mini tray that keeps the factory up (23/12). It is a separate process: it lives when the factory is stopped.

- Relancer: starts the factory (usine.ps1 start), after clearing the "wanted stop" marker.
- Arrêter: writes the marker home/arret_voulu, then stops the factory (usine.ps1 stop). Nothing relaunches it afterwards.
- Alone: when the dashboard stops answering for two checks in a row, there is no marker and the graphics card is free
  (ComfyUI idle, no model loaded in Ollama, almost no VRAM used), it relaunches. A normal Quit from the factory's own icon writes
  the same marker (cli.cmd_start), so only a stop nobody asked for is relaunched.
Menu: an info line (what is running and the state of the card), Montrer (dashboard), Relancer or Arrêter depending on the state,
Redémarrer, Quitter la garde.
Run: .venv\\Scripts\\python.exe -m usine.garde      (nothing is installed or scheduled by this module)
"""

from __future__ import annotations

import json
import subprocess
import threading
import time
import urllib.request
import webbrowser
from collections.abc import Callable
from pathlib import Path

from .tray import MenuItem, Tray

URL = "http://127.0.0.1:8765"
ID_RELAUNCH, ID_STOP, ID_QUIT_GUARD, ID_RESTART, ID_SHOW, ID_INFO = 2001, 2002, 2003, 2004, 2005, 2006
CHECK_S = 30.0
MIN_DOWN_CHECKS = 2  # a restart asked from the dashboard takes a few seconds: two failed checks in a row, never one
VRAM_FREE_MB = 2500


def _get(url: str, timeout: float = 4.0):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read()


def responds(url: str = URL) -> bool:
    try:
        _get(url + "/api/overview", 5.0)
        return True
    except OSError:
        return False


def card_busy() -> str | None:
    """Why the card is not free, or None when it is."""
    try:
        q = json.loads(_get("http://127.0.0.1:8188/queue"))
        if q.get("queue_running") or q.get("queue_pending"):
            return "ComfyUI travaille"
    except (OSError, ValueError):
        pass
    try:
        if json.loads(_get("http://127.0.0.1:11434/api/ps")).get("models"):
            return "un modèle est chargé dans Ollama"
    except (OSError, ValueError):
        pass
    try:
        used = int(subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10).stdout.split()[0])
        if used > VRAM_FREE_MB:
            return f"la carte utilise déjà {used} Mo"
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        pass
    return None


def decide(home: Path, up: bool, busy: str | None, down_checks: int, manual: bool = False, force: bool = False) -> str:
    """'relance' or 'rien : <reason>'. A click (manual) overrides the wanted-stop marker, and a busy card only with force."""
    if up:
        return "rien : usine en marche"
    if not manual and (home / "arret_voulu").exists():
        return "rien : arrêt voulu"
    if not manual and down_checks < MIN_DOWN_CHECKS:
        return "rien : arrêt trop récent"
    if busy and not force:
        return f"rien : carte occupée ({busy})"
    return "relance"


def activity(url: str = URL) -> str:
    """One line for the menu: the task in progress (and its ticket) and the card, read from the factory's overview."""
    try:
        o = json.loads(_get(url + "/api/overview", 8.0))
    except (OSError, ValueError):
        return "usine arrêtée"
    running = o.get("running") or []
    pending = ""
    try:
        r = json.loads(_get(url + "/api/chrome", 8.0)).get("restart_pending")
        if r:
            pending = "redémarrage en attente (" + "; ".join(r.get("reasons", [])) + ")" + (f", attend : {r['waiting_for']}" if r.get("waiting_for") else "")
    except (OSError, ValueError):
        pass
    task = (((running[:1] or [{}])[0] if isinstance(running, list) else running) or {}).get("task") or {}  # the overview gives a list of runs
    card = (o.get("gpu_state") or {}).get("label", "")
    doing = f"en cours : {task.get('title', '')[:60]} ({task.get('ticket_id', '')[-6:]})" if task else "rien en cours"
    line = f"{doing} · {card}" if card else doing
    return f"{pending} · {line}" if pending else line


def menu_items(up: bool, info: str, last: str) -> list[MenuItem]:
    """Info lines first, then the actions that make sense now: Relancer when stopped, Arrêter when running."""
    items = [MenuItem(ID_INFO, info, enabled=False)]
    if last:
        items.append(MenuItem(ID_INFO + 1, last, enabled=False))
    items.append(MenuItem(ID_SHOW, "Montrer", enabled=up))
    items.append(MenuItem(ID_STOP, "Arrêter") if up else MenuItem(ID_RELAUNCH, "Relancer"))
    items.append(MenuItem(ID_RESTART, "Redémarrer"))
    items.append(MenuItem(ID_QUIT_GUARD, "Quitter la garde"))
    return items


class Garde:
    def __init__(self, root: Path, home: Path, run: Callable[[list[str]], None] | None = None, up: Callable[[], bool] = responds, busy: Callable[[], str | None] = card_busy):
        self.root, self.home, self.up, self.busy = root, home, up, busy
        self.run = run or (lambda cmd: subprocess.Popen(cmd, cwd=root, creationflags=0x08000000))  # CREATE_NO_WINDOW
        self.down_checks = 0
        self.last = ""

    def _launcher(self, action: str) -> list[str]:
        return ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(self.root / "usine.ps1"), action]

    def relaunch(self, force: bool = False) -> str:
        """The Relancer button."""
        (self.home / "arret_voulu").unlink(missing_ok=True)
        self.down_checks = MIN_DOWN_CHECKS
        why = decide(self.home, self.up(), self.busy(), self.down_checks, manual=True, force=force)
        if why == "relance":
            self.run(self._launcher("start"))
        self.last = why
        return why

    def restart(self) -> None:
        """The Redémarrer button: the usine.ps1 restart (stop then start); the marker is cleared so the guard keeps watching."""
        (self.home / "arret_voulu").unlink(missing_ok=True)
        self.run(self._launcher("restart"))

    def stop(self) -> None:
        """The Arrêter button: the marker first, so the check below never sees a stop it should relaunch."""
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "arret_voulu").write_text(time.strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")
        self.run(self._launcher("stop"))

    def check(self) -> str:
        """One round of the automatic part."""
        up = self.up()
        self.down_checks = 0 if up else self.down_checks + 1
        why = decide(self.home, up, None if up else self.busy(), self.down_checks)
        if why == "relance":
            self.run(self._launcher("start"))
            self.down_checks = 0
        self.last = why
        return why

    def status(self) -> str:
        return self.last or "garde active"


class GardeTray(Tray):
    def __init__(self, garde: Garde, on_quit: Callable[[], None], **kw):
        super().__init__(on_exit=on_quit, status=garde.status, dashboard_url=URL, name="Garde usine", **kw)
        self.garde = garde

    def menu(self) -> list[MenuItem]:
        up = self.garde.up()
        return menu_items(up, activity() if up else "usine arrêtée", self.garde.last if self.garde.last.startswith("rien : carte") else "")

    def handle(self, ident: int) -> None:
        g = self.garde
        if ident == ID_SHOW:
            webbrowser.open(URL)
        elif ident == ID_RELAUNCH:
            why = g.relaunch()
            if why.startswith("rien : carte"):
                g.last = why + " : Redémarrer force"
        elif ident == ID_STOP:
            g.stop()
        elif ident == ID_RESTART:
            g.restart()
        elif ident == ID_QUIT_GUARD:
            try:
                self.on_exit()
            finally:
                self.stop()


def main() -> None:  # pragma: no cover - needs a desktop session
    root = Path(__file__).resolve().parents[2]
    from .config import load

    garde = Garde(root, Path(load().home))
    done = threading.Event()
    tray = GardeTray(garde, done.set)
    tray.start()

    def loop() -> None:
        while not done.wait(CHECK_S):
            garde.check()

    threading.Thread(target=loop, daemon=True, name="garde-check").start()
    done.wait()


if __name__ == "__main__":
    main()
