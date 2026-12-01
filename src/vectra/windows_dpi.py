"""DPI settings for the presentation window."""
import ctypes
from ctypes import wintypes
import sys


def enable_system_dpi():
    """Keep Windows from bitmap-scaling the window on the primary display."""
    if sys.platform == "win32":
        ctypes.windll.user32.SetProcessDPIAware()


def window_dpi(root):
    if sys.platform == "win32":
        get_dpi = getattr(ctypes.windll.user32, "GetDpiForWindow", None)
        if get_dpi is not None:
            get_dpi.argtypes = (wintypes.HWND,)
            get_dpi.restype = wintypes.UINT
            dpi = get_dpi(root.winfo_id())
            if dpi:
                return dpi
    return root.winfo_fpixels("1i")
