"""Windows notification-area balloon used to announce a finished task."""
import ctypes
from ctypes import wintypes
import threading

_NIM_ADD, _NIM_MODIFY, _NIM_DELETE = 0, 1, 2
_NIF_ICON, _NIF_TIP, _NIF_INFO = 0x2, 0x4, 0x10
_NIIF_INFO = 0x1
_IDI_INFORMATION = 32516
_UID = 0x5EED


class _NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ('cbSize', wintypes.DWORD),
        ('hWnd', wintypes.HWND),
        ('uID', wintypes.UINT),
        ('uFlags', wintypes.UINT),
        ('uCallbackMessage', wintypes.UINT),
        ('hIcon', wintypes.HICON),
        ('szTip', wintypes.WCHAR * 128),
        ('dwState', wintypes.DWORD),
        ('dwStateMask', wintypes.DWORD),
        ('szInfo', wintypes.WCHAR * 256),
        ('uTimeout', wintypes.UINT),
        ('szInfoTitle', wintypes.WCHAR * 64),
        ('dwInfoFlags', wintypes.DWORD),
        ('guidItem', ctypes.c_byte * 16),
        ('hBalloonIcon', wintypes.HICON),
    ]


def _int_resource(value):
    """MAKEINTRESOURCE: pass a small integer where the API expects an id string."""
    return ctypes.cast(ctypes.c_void_p(value), wintypes.LPCWSTR)


def notify(hwnd, title, message, seconds=8):
    """Show a Windows notification through the shell; True when the shell accepted it."""
    if not hwnd:
        return False
    data = _NOTIFYICONDATAW()
    data.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
    data.hWnd = hwnd
    data.uID = _UID
    data.uFlags = _NIF_ICON | _NIF_TIP | _NIF_INFO
    data.hIcon = ctypes.windll.user32.LoadIconW(None, _int_resource(_IDI_INFORMATION))
    data.szTip = (title or '')[:127]
    data.szInfoTitle = (title or '')[:63]
    data.szInfo = (message or '')[:255]
    data.dwInfoFlags = _NIIF_INFO
    data.uTimeout = int(max(5, seconds) * 1000)
    shell = ctypes.windll.shell32
    shell.Shell_NotifyIconW(_NIM_ADD, ctypes.byref(data))
    accepted = bool(shell.Shell_NotifyIconW(_NIM_MODIFY, ctypes.byref(data)))
    # Keep the tray entry a little longer than the balloon, then clean it up.
    threading.Timer(max(5, seconds) + 6,
                    lambda: shell.Shell_NotifyIconW(_NIM_DELETE, ctypes.byref(data))).start()
    return accepted
