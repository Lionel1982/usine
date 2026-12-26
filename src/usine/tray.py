"""Taskbar icon for the factory (Windows notification area), with a menu: status, "Voir" (opens the dashboard), "Quitter".

Pure standard library (ctypes): nothing to install. The icon is created by the loop's own process and lives exactly as long
as the loop does, so "the icon is there" means "the factory is running". Exit stops the loop cleanly (the `stop` event the
loop already honours), then removes the icon.

Run it from the loop:

    tray = Tray(on_exit=stop.set, status=lambda: "R26 developer, 3 to validate", dashboard_url="http://127.0.0.1:8765")
    tray.start()          # starts a thread; does nothing on a system without a notification area
    ...
    tray.stop()           # removes the icon

Everything that talks to Windows is isolated in `_Win32`, so the rest (menu items, status text) is testable anywhere.
"""

from __future__ import annotations

import os
import threading
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass

WM_USER = 0x0400
WM_TRAY = WM_USER + 20
WM_COMMAND = 0x0111
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_RBUTTONUP = 0x0205
WM_LBUTTONDBLCLK = 0x0203
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x1, 0x2, 0x4
NIF_INFO = 0x10
NIN_BALLOONUSERCLICK = 0x0405
ID_STATUS, ID_DASHBOARD, ID_EXIT = 1001, 1002, 1003
LABEL_VIEW, LABEL_QUIT = "Voir", "Quitter"  # menu entries as the owner named them: View opens the dashboard, Quit stops the factory
TIP_MAX = 127  # NOTIFYICONDATAW.szTip holds 128 UTF-16 units including the terminator


@dataclass(frozen=True)
class MenuItem:
    ident: int
    label: str
    enabled: bool = True


def tooltip(status: str, name: str = "Usine") -> str:
    """Hover text: the name and one status line, cut to what Windows accepts."""
    text = f"{name} - {status}".strip(" -") if status else name
    return text if len(text) <= TIP_MAX else text[: TIP_MAX - 1] + "…"


def menu_items(status: str, dashboard_url: str | None) -> list[MenuItem]:
    """The context menu, in order. The status line is informational (disabled); Exit is always last."""
    items = [MenuItem(ID_STATUS, status or "running", enabled=False)]
    if dashboard_url:
        items.append(MenuItem(ID_DASHBOARD, LABEL_VIEW))
    items.append(MenuItem(ID_EXIT, LABEL_QUIT))
    return items


class Tray:
    def __init__(
        self,
        on_exit: Callable[[], None],
        status: Callable[[], str] | None = None,
        dashboard_url: str | None = None,
        name: str = "Usine",
        refresh_s: float = 30.0,
        win32: object | None = None,
        notices: Callable[[], list[tuple[str, str]]] | None = None,
    ):
        self.notices = notices
        self._told: set[str] = set()
        self.on_exit = on_exit
        self.status = status or (lambda: "")
        self.dashboard_url = dashboard_url
        self.name = name
        self.refresh_s = refresh_s
        self._win = win32 if win32 is not None else (_Win32() if os.name == "nt" else None)
        self._thread: threading.Thread | None = None
        self._done = threading.Event()
        self.started = False

    # ---- what a click does (no Windows needed)

    def menu(self) -> list[MenuItem]:
        return menu_items(self.current_status(), self.dashboard_url)

    def current_status(self) -> str:
        try:
            return str(self.status())
        except Exception as e:  # a failing status must never take the icon down
            return f"status unavailable ({type(e).__name__})"

    def new_notices(self) -> list[str]:
        """Texts to pop up now: each notice once per run of the icon."""
        if self.notices is None:
            return []
        try:
            rows = self.notices()
        except Exception:  # a failing feed must never take the icon down
            return []
        new = [(i, text) for i, text in rows if i not in self._told]
        self._told.update(i for i, _ in new)
        return [text for _, text in new]

    def handle(self, ident: int) -> None:
        if ident == ID_DASHBOARD and self.dashboard_url:
            webbrowser.open(self.dashboard_url)
        elif ident == ID_EXIT:
            try:
                self.on_exit()
            finally:
                self.stop()

    # ---- life cycle

    def start(self) -> bool:
        """Show the icon. Returns False when there is no notification area (not Windows, or no desktop session)."""
        if self._win is None or self._thread is not None:
            return False
        self._thread = threading.Thread(target=self._run, name="usine-tray", daemon=True)
        self._thread.start()
        self._done.wait(5.0)  # the thread says when the icon is up (or failed)
        return self.started

    def stop(self) -> None:
        if self._win is not None:
            self._win.post_close()

    def _run(self) -> None:
        try:
            self._win.run(self)
        except Exception:
            self.started = False
        finally:
            self._done.set()


class _Win32:
    """The only code that calls Windows. A hidden window receives the icon's messages; closing it removes the icon."""

    def __init__(self) -> None:
        self.hwnd = None

    def post_close(self) -> None:
        if self.hwnd:
            import ctypes

            ctypes.windll.user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)

    def run(self, tray: Tray) -> None:  # pragma: no cover - needs a Windows desktop session
        import ctypes
        from ctypes import wintypes

        u32, k32, s32 = ctypes.windll.user32, ctypes.windll.kernel32, ctypes.windll.shell32
        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        u32.DefWindowProcW.restype = LRESULT
        u32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]

        class WNDCLASS(ctypes.Structure):
            _fields_ = [
                ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH), ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
            ]

        class NOTIFYICONDATA(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT), ("uFlags", wintypes.UINT),
                ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON), ("szTip", wintypes.WCHAR * 128),
                ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD), ("szInfo", wintypes.WCHAR * 256), ("uVersion", wintypes.UINT),
                ("szInfoTitle", wintypes.WCHAR * 64), ("dwInfoFlags", wintypes.DWORD), ("guidItem", ctypes.c_byte * 16),
                ("hBalloonIcon", wintypes.HICON),
            ]

        nid = NOTIFYICONDATA()

        def notify(op: int) -> None:
            s32.Shell_NotifyIconW(op, ctypes.byref(nid))

        def show_menu(hwnd) -> None:
            menu = u32.CreatePopupMenu()
            for it in tray.menu():
                u32.AppendMenuW(menu, 0 if it.enabled else 0x1, it.ident, it.label)  # 0x1 = MF_GRAYED
            pt = wintypes.POINT()
            u32.GetCursorPos(ctypes.byref(pt))
            u32.SetForegroundWindow(hwnd)  # without it the menu does not close when the user clicks elsewhere
            cmd = u32.TrackPopupMenu(menu, 0x100, pt.x, pt.y, 0, hwnd, None)  # 0x100 = TPM_RETURNCMD
            u32.DestroyMenu(menu)
            if cmd:
                tray.handle(cmd)

        def proc(hwnd, msg, wparam, lparam):
            if msg == WM_TRAY and lparam == WM_RBUTTONUP:
                show_menu(hwnd)
            elif msg == WM_TRAY and lparam in (WM_LBUTTONDBLCLK, NIN_BALLOONUSERCLICK):
                tray.handle(ID_DASHBOARD)
            elif msg == WM_CLOSE:
                notify(NIM_DELETE)
                u32.DestroyWindow(hwnd)
            elif msg == WM_DESTROY:
                u32.PostQuitMessage(0)
            return u32.DefWindowProcW(hwnd, msg, wparam, lparam)

        cb = WNDPROC(proc)  # kept referenced for the life of the loop
        cls = WNDCLASS()
        cls.lpfnWndProc = cb
        cls.hInstance = k32.GetModuleHandleW(None)
        cls.lpszClassName = "UsineTrayWindow"
        u32.RegisterClassW(ctypes.byref(cls))
        self.hwnd = u32.CreateWindowExW(0, cls.lpszClassName, "Usine", 0, 0, 0, 0, 0, None, None, cls.hInstance, None)
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATA)
        nid.hWnd, nid.uID, nid.uFlags, nid.uCallbackMessage = self.hwnd, 1, NIF_MESSAGE | NIF_ICON | NIF_TIP, WM_TRAY
        nid.hIcon = u32.LoadIconW(None, ctypes.c_wchar_p(32516))  # IDI_INFORMATION: a stock icon, nothing to ship
        nid.szTip = tooltip(tray.current_status(), tray.name)
        notify(NIM_ADD)
        tray.started = True
        tray._done.set()

        stop_refresh = threading.Event()

        def pop_up() -> None:
            texts = tray.new_notices()
            if not texts:
                return
            flags = nid.uFlags
            nid.uFlags = flags | NIF_INFO
            nid.szInfoTitle = f"{tray.name} : nouvel outil installé"[:63]
            nid.szInfo = (texts[-1] + (f" (et {len(texts) - 1} autre(s))" if len(texts) > 1 else ""))[:255]
            nid.dwInfoFlags = 0x1  # NIIF_INFO
            notify(NIM_MODIFY)
            nid.uFlags = flags

        def refresh() -> None:
            pop_up()
            while not stop_refresh.wait(tray.refresh_s):
                nid.szTip = tooltip(tray.current_status(), tray.name)
                notify(NIM_MODIFY)
                pop_up()

        threading.Thread(target=refresh, daemon=True).start()
        msg = wintypes.MSG()
        while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))
        stop_refresh.set()
