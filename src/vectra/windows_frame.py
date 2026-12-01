"""Captionless Tk windows with Windows taskbar, resizing, and movement."""
import ctypes
from ctypes import wintypes


GWL_STYLE = -16
GWL_EXSTYLE = -20
WS_CAPTION = 0x00C00000
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
WM_NCLBUTTONDOWN = 0x00A1
HTCAPTION = 2
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_BORDER_COLOR = 34
DWMWA_CAPTION_COLOR = 35


def use_client_header(root, background, border):
    """Remove the system caption before showing Tk's top-level wrapper."""
    root.update_idletasks()
    hwnd = int(root.wm_frame(), 0)
    user32 = ctypes.windll.user32
    user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.GetWindowLongW.restype = wintypes.LONG
    user32.SetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.LONG)
    user32.SetWindowLongW.restype = wintypes.LONG
    user32.GetClientRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
    user32.AdjustWindowRectEx.argtypes = (ctypes.POINTER(wintypes.RECT), wintypes.DWORD,
                                         wintypes.BOOL, wintypes.DWORD)
    user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wintypes.UINT)

    style = user32.GetWindowLongW(hwnd, GWL_STYLE) & ~WS_CAPTION
    extended_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    rect = wintypes.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(rect))
    user32.AdjustWindowRectEx(ctypes.byref(rect), style, False, extended_style)
    # Retain the native sizing border and system buttons' window styles for the taskbar.
    user32.SetWindowLongW(hwnd, GWL_STYLE, style)
    user32.SetWindowPos(hwnd, None, 0, 0, rect.right - rect.left, rect.bottom - rect.top,
                        SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED)

    set_attribute = ctypes.windll.dwmapi.DwmSetWindowAttribute
    set_attribute.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
    dark_mode = wintypes.BOOL(True)
    set_attribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.byref(dark_mode), ctypes.sizeof(dark_mode))
    # Windows can paint the top sizing inset even with WS_CAPTION removed.
    for attribute, color in ((DWMWA_BORDER_COLOR, border), (DWMWA_CAPTION_COLOR, background)):
        red, green, blue = (channel // 257 for channel in root.winfo_rgb(color))
        color_ref = wintypes.DWORD(red | (green << 8) | (blue << 16))
        set_attribute(hwnd, attribute, ctypes.byref(color_ref), ctypes.sizeof(color_ref))


def begin_system_move(event):
    user32 = ctypes.windll.user32
    hwnd = int(event.widget.winfo_toplevel().wm_frame(), 0)
    user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    position = (event.x_root & 0xFFFF) | ((event.y_root & 0xFFFF) << 16)
    user32.ReleaseCapture()
    # Let Windows handle mouse capture, snapping, and movement after Tk returns.
    user32.PostMessageW(hwnd, WM_NCLBUTTONDOWN, HTCAPTION, position)
    return "break"
