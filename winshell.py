"""The parts only Windows can do. Everything here hands over to Windows' own dialogs."""
import ctypes, os, sys
from ctypes import wintypes

from PySide6.QtCore import QProcess

WINDOWS = sys.platform == "win32"


def properties(hwnd, path):
    """The real Properties window, for files, folders and drives (Sharing tab included)."""
    class Info(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG), ("hwnd", wintypes.HWND),
                    ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
                    ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
                    ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
                    ("dwHotKey", wintypes.DWORD), ("hIcon", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]

    info = Info(cbSize=ctypes.sizeof(Info), fMask=0x0C, hwnd=hwnd, lpVerb="properties",  # 0x0C: invoke by id list
                lpFile=os.path.normpath(path), nShow=1)
    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(info)):
        raise ctypes.WinError()


def open_with(path):
    if not QProcess.startDetached("rundll32.exe", ["shell32.dll,OpenAs_RunDLL", os.path.normpath(path)])[0]:
        raise OSError("Windows could not show the list of apps.")


def context_menu(hwnd, paths):
    """Windows' own right-click menu, with the entries other programs add. Needs pywin32.
    shortcut: submenus that Windows fills only when opened may be empty; forward IContextMenu2 messages if so."""
    import win32con, win32gui
    from win32com.shell import shell, shellcon

    folder = shell.SHGetDesktopFolder().BindToObject(
        shell.SHParseDisplayName(os.path.normpath(paths[0].parent), 0)[0], None, shell.IID_IShellFolder)
    items = [folder.ParseDisplayName(hwnd, None, p.name)[1] for p in paths]
    handler = folder.GetUIObjectOf(hwnd, items, shell.IID_IContextMenu, 0)[1]
    menu = win32gui.CreatePopupMenu()
    try:
        handler.QueryContextMenu(menu, 0, 1, 0x7FFF, shellcon.CMF_NORMAL)
        x, y = win32gui.GetCursorPos()
        win32gui.SetForegroundWindow(hwnd)
        chosen = win32gui.TrackPopupMenu(menu, win32con.TPM_RETURNCMD | win32con.TPM_LEFTALIGN, x, y, 0, hwnd, None)
        if chosen:
            handler.InvokeCommand((0, hwnd, chosen - 1, None, None, win32con.SW_SHOWNORMAL, 0, None))
    finally:
        win32gui.DestroyMenu(menu)


def map_drive(hwnd):
    ctypes.windll.mpr.WNetConnectionDialog(hwnd, 1)


def disconnect_drive(hwnd):
    ctypes.windll.mpr.WNetDisconnectDialog(hwnd, 1)


def open_network():
    QProcess.startDetached("explorer.exe", ["shell:NetworkPlacesFolder"])


def removable(root):
    return WINDOWS and ctypes.windll.kernel32.GetDriveTypeW(str(root)) == 2


def eject(root):
    letter = str(root)[:1]
    if not letter.isalpha():
        raise OSError("That drive has no letter.")
    QProcess.startDetached("powershell.exe", [
        "-NoProfile", "-WindowStyle", "Hidden", "-Command",
        f"(New-Object -ComObject Shell.Application).NameSpace(17).ParseName('{letter}:').InvokeVerb('Eject')"])


def format_drive(hwnd, root):
    """Windows' Format window, which asks before it erases anything. Removable drives only."""
    if not removable(root):
        raise OSError("Only removable drives can be formatted from here.")
    ctypes.windll.shell32.SHFormatDrive(hwnd, ord(str(root)[0].upper()) - ord("A"), 0xFFFF, 0)
