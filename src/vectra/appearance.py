"""Palettes and the saved desktop theme."""
from dataclasses import dataclass
import json
import tkinter as tk
from tkinter import ttk


@dataclass(frozen=True)
class Palette:
    background: str
    panel: str
    text: str
    muted: str
    positive: str
    link: str
    line: str
    warning: str
    action: str
    action_hover: str
    on_action: str
    disabled: str
    disabled_text: str
    selection: str


PALETTES = {
    "dark": Palette("#101726", "#182437", "#edf4fc", "#a5b8cb", "#69e4c7", "#93bdfa",
                    "#2c4058", "#ffce88", "#65ddc3", "#83ebd4", "#0c2926",
                    "#34475c", "#a5b8cb", "#29466b"),
    "light": Palette("#edf3f8", "#ffffff", "#152c40", "#4b6273", "#077b6d", "#2456a8",
                     "#d6e3ef", "#86510c", "#087769", "#056458", "#ffffff",
                     "#d7e3ea", "#4b6273", "#dce9fa"),
}
FONT = "Segoe UI"


def load_theme(directory):
    try:
        name = json.loads((directory / "preferences.json").read_text(encoding="utf-8"))["theme"]
    except (OSError, ValueError, TypeError, KeyError):
        return "dark"
    return name if isinstance(name, str) and name in PALETTES else "dark"


def save_theme(directory, name):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "preferences.json").write_text(json.dumps({"theme": name}) + "\n", encoding="utf-8")


def style_widgets(root, palette, *, font=FONT):
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", font=(font, 10), background=palette.panel, foreground=palette.text,
                    fieldbackground=palette.panel, bordercolor=palette.line,
                    lightcolor=palette.line, darkcolor=palette.line,
                    troughcolor=palette.background, arrowcolor=palette.muted,
                    selectbackground=palette.selection, selectforeground=palette.text,
                    insertcolor=palette.text)
    style.configure("Treeview", background=palette.panel, fieldbackground=palette.panel,
                    foreground=palette.text, rowheight=29, borderwidth=0)
    style.configure("Treeview.Heading", background=palette.background,
                    foreground=palette.muted, font=(font, 9, "bold"), padding=(8, 7))
    style.map("Treeview", background=[("selected", palette.selection)],
              foreground=[("selected", palette.text)])
    style.map("Treeview.Heading", background=[("active", palette.selection)])
    style.configure("TNotebook", background=palette.background, borderwidth=0)
    style.configure("TNotebook.Tab", background=palette.background, foreground=palette.muted,
                    bordercolor=palette.line, lightcolor=palette.line, darkcolor=palette.line, padding=(14, 8))
    style.map("TNotebook.Tab", background=[("selected", palette.panel), ("active", palette.selection)],
              foreground=[("selected", palette.text)])
    style.configure("TCombobox", padding=6)
    style.map("TCombobox", fieldbackground=[("readonly", palette.panel)],
              foreground=[("readonly", palette.text)],
              selectbackground=[("readonly", palette.panel)],
              selectforeground=[("readonly", palette.text)])
    style.configure("TEntry", padding=6)
    style.configure("TButton", background=palette.selection, foreground=palette.text,
                    bordercolor=palette.line, lightcolor=palette.line, darkcolor=palette.line, padding=(10, 6))
    style.map("TButton", background=[("active", palette.line)])
    style.configure("Vertical.TScrollbar", troughcolor=palette.background, background=palette.line,
                    bordercolor=palette.panel, lightcolor=palette.line, darkcolor=palette.line,
                    arrowcolor=palette.muted)
    style.map("Vertical.TScrollbar", background=[("active", palette.selection)])
    for option, color in (("background", palette.panel), ("foreground", palette.text),
                          ("selectBackground", palette.selection), ("selectForeground", palette.text)):
        root.option_add(f"*TCombobox*Listbox.{option}", color, "interactive")


def recolor(root, old, new):
    """Replace a widget's existing palette colors while keeping its role and text."""
    # Some colors have several roles in one theme. Button roles are handled below.
    options_by_color = {getattr(old, name): getattr(new, name)
                        for name in ("background", "panel", "text", "muted", "positive",
                                     "link", "line", "warning", "disabled", "selection")}
    stack = [root]
    while stack:
        widget = stack.pop()
        stack.extend(widget.winfo_children())
        if isinstance(widget, ttk.Widget):
            continue
        changes = {}
        for option in ("background", "foreground", "activebackground", "activeforeground",
                       "disabledforeground", "highlightbackground", "highlightcolor",
                       "insertbackground", "selectbackground", "selectforeground"):
            if option not in widget.keys():
                continue
            previous = widget.cget(option)
            if isinstance(widget, tk.Button) and option == "background" and previous == old.action:
                changes[option] = new.action
            elif isinstance(widget, tk.Button) and option == "activebackground" and previous == old.action_hover:
                changes[option] = new.action_hover
            elif isinstance(widget, tk.Button) and option.endswith("foreground") and previous == old.on_action:
                changes[option] = new.on_action
            elif previous in options_by_color:
                changes[option] = options_by_color[previous]
        if changes:
            widget.configure(**changes)
