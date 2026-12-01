"""Windows presentation window for the one-laptop inference pilot."""
from dataclasses import replace
from pathlib import Path
from queue import Empty, Queue
import sys
from threading import Thread
import tkinter as tk
from tkinter import filedialog, font, messagebox, ttk

from .appearance import PALETTES, style_widgets
from .batches import check_count
from .codec import parse_test_budget
from .dashboard import coin
from .numeric_batch import read_rows
from .parallel_pilot import export_csv, load_labels, partition
from .pilot_chain import paid_pilot
from .windows_dpi import enable_system_dpi, window_dpi
from .windows_frame import begin_system_move, use_client_header


DEMO_PALETTE = replace(
    PALETTES["dark"],
    background="#000000", panel="#000000", selection="#000000", disabled="#000000",
    text="#91f5aa", muted="#8ac394", disabled_text="#608d6a",
    line="#3c6247", action="#6ed78b", action_hover="#bbffcb",
    positive="#7dafff", warning="#ff777f",
)
MARK_ASSETS = Path(__file__).with_name("assets")
DEMO_TITLE = "Quorvane Demo 1.0.7"
DEMO_FONT = "Consolas"
MINIMIZE, MAXIMIZE, RESTORE, CLOSE = "\ue921", "\ue922", "\ue923", "\ue8bb"


def style_demo(root, palette, px):
    for name in font.names(root):
        font.nametofont(name, root).configure(family=DEMO_FONT)
    style_widgets(root, palette, font=DEMO_FONT)
    style = ttk.Style(root)
    focus_outline = [("focus", palette.action), ("active", palette.action)]
    style.configure(".", focuscolor=palette.action)
    style.map(".", background=[], selectbackground=[], selectforeground=[],
              foreground=[("disabled", palette.disabled_text)])
    style.configure("TButton", padding=(px(11), px(6)))
    style.map("TButton", background=[], foreground=[("disabled", palette.disabled_text)],
              bordercolor=focus_outline, lightcolor=focus_outline, darkcolor=focus_outline)
    style.configure("Launch.TButton", bordercolor=palette.action, lightcolor=palette.action,
                    darkcolor=palette.action, padding=(px(18), px(7)), font=(DEMO_FONT, 10, "bold"))
    launch_outline = [("disabled", palette.line), ("focus", palette.action_hover),
                      ("active", palette.action_hover)]
    style.map("Launch.TButton", bordercolor=launch_outline, lightcolor=launch_outline,
              darkcolor=launch_outline)
    style.configure("TCombobox", padding=(px(7), px(5)))
    style.map("TCombobox", background=[], bordercolor=focus_outline, arrowcolor=[])
    style.configure("TEntry", padding=(px(7), px(5)), selectforeground=palette.action_hover)
    style.map("TEntry", bordercolor=focus_outline, lightcolor=focus_outline, background=[])
    style.configure("TCheckbutton", indicatorbackground=palette.background, indicatorforeground=palette.text,
                    indicatorsize=px(13), indicatormargin=(0, 0, px(5), 0),
                    upperbordercolor=palette.line, lowerbordercolor=palette.line)
    style.map("TCheckbutton", indicatorbackground=[])
    style.configure("Treeview", rowheight=px(32))
    style.map("Treeview", foreground=[("selected", palette.action_hover)])
    style.configure("Treeview.Heading", font=(DEMO_FONT, 10, "bold"), padding=(px(7), px(8)), relief="flat")
    style.configure("Vertical.TScrollbar", background=palette.background, gripcount=0)
    root.option_add("*TCombobox*Listbox.selectForeground", palette.action_hover, "interactive")
    root.option_add("*TCombobox*Listbox.font", (DEMO_FONT, 10), "interactive")


def add_window_controls(root, parent, drag_widgets, close, palette, px):
    style = ttk.Style(root)
    style.configure("Window.TButton", font=("Segoe MDL2 Assets", 10), width=3,
                    padding=(px(4), px(5)), bordercolor=palette.background,
                    lightcolor=palette.background, darkcolor=palette.background)
    style.map("Close.Window.TButton", foreground=[("active", palette.warning)])

    buttons = ttk.Frame(parent)
    buttons.pack(anchor="e")
    ttk.Button(buttons, name="minimize", style="Window.TButton", text=MINIMIZE,
               command=root.iconify).pack(side="left")

    def toggle_zoom():
        root.state("normal" if root.state() == "zoomed" else "zoomed")
        sync_zoom()

    def sync_zoom(event=None):
        if event is None or event.widget is root:
            zoom.configure(text=RESTORE if root.state() == "zoomed" else MAXIMIZE)

    zoom = ttk.Button(buttons, name="zoom", style="Window.TButton", text=MAXIMIZE, command=toggle_zoom)
    zoom.pack(side="left")
    ttk.Button(buttons, name="close", style="Close.Window.TButton", text=CLOSE,
               command=close).pack(side="left")
    root.bind("<Configure>", sync_zoom, add="+")

    def zoom_from_header(_event):
        toggle_zoom()
        return "break"

    for widget in drag_widgets:
        widget.bind("<ButtonPress-1>", begin_system_move)
        widget.bind("<Double-Button-1>", zoom_from_header)


def launch(model, label_file):
    enable_system_dpi()
    root = tk.Tk()
    root.withdraw()
    root.title(DEMO_TITLE)
    dpi = window_dpi(root)
    root.tk.call("tk", "scaling", dpi / 72)

    def px(value):
        return round(value * dpi / 96)

    width = min(px(1000), root.winfo_screenwidth() - px(24))
    height = min(px(622), root.winfo_screenheight() - px(86))
    root.geometry(f"{width}x{height}")
    root.minsize(min(px(885), width), min(px(520), height))
    palette = DEMO_PALETTE
    root.configure(bg=palette.background)
    style_demo(root, palette, px)
    marks = {size: tk.PhotoImage(master=root, file=MARK_ASSETS / f"quorvane-mark-{size}.png")
             for size in (16, 24, 32, 48, 64, 96)}
    root.iconphoto(True, *marks.values())

    panel = tk.Frame(root, bg=palette.background, padx=px(22), pady=px(16))
    panel.pack(fill="both", expand=True)

    def label(parent, text, size=10, color=palette.text, bold=False, background=palette.background):
        return tk.Label(parent, text=text, font=(DEMO_FONT, size, "bold" if bold else "normal"),
                        fg=color, bg=background, anchor="w", justify="left", padx=0, pady=0)

    header = tk.Frame(panel, bg=palette.background)
    header.pack(fill="x", pady=(0, px(12)))
    mark = marks[min((32, 48, 64, 96), key=lambda size: abs(size - px(43)))]
    mark_label = tk.Label(header, image=mark, bg=palette.background, padx=0, pady=0)
    mark_label.pack(side="left", padx=(0, px(10)))
    heading = tk.Frame(header, bg=palette.background)
    heading.pack(side="left")
    title_label = label(heading, DEMO_TITLE, 25, bold=True)
    title_label.pack(anchor="w")
    subtitle_label = label(heading, "Распределённые вычисления · локальная цепочка Genesis", 10, palette.muted)
    subtitle_label.pack(anchor="w", pady=(px(3), 0))
    header_actions = ttk.Frame(header)
    header_actions.pack(side="right", anchor="n")

    settings = tk.Frame(panel, bg=palette.panel, highlightthickness=1, highlightbackground=palette.line)
    settings.pack(fill="x", pady=(0, px(10)))
    sources = ttk.Frame(settings)
    sources.pack(fill="x", padx=px(12), pady=(px(9), px(4)))
    files = []
    state = {"report": None, "running": False}
    events = Queue()
    count = tk.StringVar(value="3")
    budget = tk.StringVar(value="100")
    fail = tk.BooleanVar(value=False)
    operations = {"Изображения · MobileNetV2": "images", "Числа · CSV": "numeric"}
    mode = tk.StringVar(value=next(iter(operations)))
    verifications = {"VP‑1 · полный пересчёт": "VP1", "VP‑2 · выборка": "VP2"}
    verification = tk.StringVar(value=next(iter(verifications)))
    picked = label(settings, "Выбрано файлов: 0", color=palette.muted, background=palette.panel)
    picked.pack(anchor="w", padx=px(12))
    controls = ttk.Frame(settings)
    controls.pack(fill="x", padx=px(12), pady=(px(5), px(9)))

    timeline = tk.Frame(panel, bg=palette.background)
    timeline.pack(fill="x", pady=(0, px(10)))
    stages = {}
    for index, (key, name) in enumerate((("compute", "Распределение"), ("commit", "Фиксация"),
                                          ("challenge", "Запрос проверки"), ("settle", "Расчёт"))):
        timeline.columnconfigure(index, weight=1, uniform="stage")
        cell = tk.Frame(timeline, bg=palette.panel, highlightthickness=1, highlightbackground=palette.line)
        cell.grid(row=0, column=index, sticky="ew", padx=(0, px(9) if index < 3 else 0))
        label(cell, name, color=palette.muted, background=palette.panel).pack(
            anchor="w", padx=px(12), pady=(px(6), 0))
        value = label(cell, "—", size=14, color=palette.muted, bold=True, background=palette.panel)
        value.pack(anchor="w", padx=px(12), pady=(px(2), px(6)))
        stages[key] = (cell, value)

    def mark_stage(key, text):
        cell, value = stages[key]
        color = palette.positive if text != "—" else palette.line
        cell.configure(highlightbackground=color)
        value.configure(text=text, fg=palette.positive if text != "—" else palette.muted)

    def reset_timeline():
        for key in stages:
            mark_stage(key, "—")

    results_header = tk.Frame(panel, bg=palette.background)
    results_header.pack(fill="x", pady=(0, px(6)))
    label(results_header, "Результаты по блокам", size=12, bold=True).pack(side="left")

    status = label(panel, "Выбери изображения или подготовь сценарий защиты.", color=palette.muted)
    status.configure(wraplength=width - px(44))
    status.pack(side="bottom", fill="x", pady=(px(10), 0))
    panel.bind("<Configure>", lambda event: status.configure(wraplength=max(1, event.width - px(44))))

    table = tk.Frame(panel, bg=palette.panel, highlightthickness=1, highlightbackground=palette.line)
    table.pack(fill="both", expand=True)
    board = ttk.Treeview(table, columns=("slot", "worker", "pid", "range", "time", "proof", "checked", "payout"),
                         show="headings", height=4)
    for key, title, column_width in (
        ("slot", "Блок", 55), ("worker", "Исполнитель", 105), ("pid", "Процесс", 68),
        ("range", "Диапазон", 82), ("time", "Работа, мс", 87), ("proof", "Корень Меркла", 148),
        ("checked", "Проверено", 88), ("payout", "Выплата, VCT", 104),
    ):
        board.heading(key, text=title, anchor="center")
        board.column(key, width=px(column_width), minwidth=px(column_width), anchor="center")
    board.tag_configure("reassigned", foreground=palette.warning)
    scroll = ttk.Scrollbar(table, orient="vertical", command=board.yview)
    scroll.pack(side="right", fill="y")
    board.configure(yscrollcommand=scroll.set)
    board.pack(side="left", fill="both", expand=True)

    def show_source(paths):
        files[:] = paths
        numeric = operations[mode.get()] == "numeric"
        description = f"CSV: {Path(files[0]).name}" if numeric and files else f"Выбрано файлов: {len(files)}"
        picked.configure(text=description if files or not numeric else "Выбери CSV или открой пример.")
        state["report"] = None
        download.configure(state="disabled")
        board.delete(*board.get_children())
        reset_timeline()
        status.configure(text="Готово к запуску." if files else
                         ("Нужны целые числа без заголовка." if numeric else "Выбери от 2 до 32 PNG или JPEG."),
                         fg=palette.muted)

    def change_mode(_event=None):
        numeric = operations[mode.get()] == "numeric"
        choose_button.configure(text="Выбрать CSV" if numeric else "Выбрать изображения")
        sample_button.configure(state="normal" if numeric else "disabled")
        show_source(())

    def prepare_demo():
        mode.set("Числа · CSV")
        change_mode()
        verification.set("VP‑2 · выборка")
        count.set("3")
        budget.set("90")
        fail.set(True)
        show_source((model.parent / "example-numbers.csv",))
        status.configure(text="Готово к показу. 9 строк, 3 исполнителя, VP‑2 и отказ одного майнера.",
                         fg=palette.text)
        start_button.focus_set()

    def choose():
        if operations[mode.get()] == "numeric":
            selected = filedialog.askopenfilename(parent=root, filetypes=[("CSV", "*.csv")])
            if selected:
                show_source((selected,))
        else:
            selected = filedialog.askopenfilenames(parent=root, filetypes=[("PNG и JPEG", "*.png *.jpg *.jpeg")])
            if selected:
                show_source(selected)

    def execute():
        try:
            workers = int(count.get())
            operation = operations[mode.get()]
            verify_mode = verifications[verification.get()]
            if operation == "images":
                for first, last in partition(len(files), workers):
                    check_count(verify_mode, last - first)
            elif not files:
                raise ValueError("Выбери CSV или открой пример.")
        except ValueError as error:
            status.configure(text=str(error), fg=palette.warning)
            return
        try:
            budget_atoms = parse_test_budget(budget.get())
            if budget_atoms < len(files):
                raise ValueError
        except ValueError:
            status.configure(text="Введи бюджет до 10 000 VCT, минимум по одной атомарной единице на файл.",
                             fg=palette.warning)
            return
        state.update(running=True, report=None)
        board.delete(*board.get_children())
        reset_timeline()
        demo_button.configure(state="disabled")
        choose_button.configure(state="disabled")
        sample_button.configure(state="disabled")
        mode_control.configure(state="disabled")
        verification_control.configure(state="disabled")
        start_button.configure(state="disabled")
        worker_count.configure(state="disabled")
        budget_entry.configure(state="disabled")
        control_failure.configure(state="disabled")
        download.configure(state="disabled")
        paths = tuple(files)
        simulate_failure = fail.get()

        def work():
            try:
                inputs = read_rows(Path(paths[0])) if operation == "numeric" else paths
                for first, last in partition(len(inputs), workers):
                    check_count(verify_mode, last - first)
                if budget_atoms < len(inputs):
                    raise ValueError("Для бюджета нужна хотя бы одна атомарная единица VCT на строку.")
                report = paid_pilot(inputs, model, workers, budget_atoms,
                                    lambda key, value: events.put((key, value)),
                                    simulate_failure=simulate_failure, operation=operation,
                                    verification=verify_mode)
                events.put(("complete", report))
            except Exception as error:
                events.put(("error", str(error)))

        Thread(target=work, daemon=True).start()

    def save():
        path = filedialog.asksaveasfilename(parent=root, title="Сохранить результаты",
                                            initialfile="quorvane-batch.csv", defaultextension=".csv",
                                            filetypes=[("CSV", "*.csv")])
        if path:
            try:
                report = state["report"]
                labels = load_labels(label_file) if report["operation"] == "images" else []
                export_csv(path, files, labels, report)
            except (OSError, ValueError) as error:
                messagebox.showerror("Не удалось сохранить CSV", str(error), parent=root)

    def poll():
        while True:
            try:
                kind, value = events.get_nowait()
            except Empty:
                break
            if kind == "status":
                status.configure(text=value, fg=palette.muted)
            elif kind == "ready":
                mark_stage("compute", f"{len(value)} процесса")
                for slot, pid, first, last in value:
                    board.insert("", "end", iid=str(slot),
                                 values=(slot, slot, pid, f"{first}–{last}", "—", "—", "—", "—"))
            elif kind == "retry":
                slot = str(value["slot"])
                board.set(slot, "worker", f"{value['from_worker']} → {value['to_worker']}")
                board.set(slot, "pid", str(value["to_pid"]))
                board.item(slot, tags=("reassigned",))
                status.configure(text=f"Блок {value['slot']} передан исполнителю {value['to_worker']}.",
                                 fg=palette.warning)
            elif kind == "stage":
                mark_stage(*value)
            else:
                state["running"] = False
                demo_button.configure(state="normal")
                choose_button.configure(state="normal")
                mode_control.configure(state="readonly")
                verification_control.configure(state="readonly")
                sample_button.configure(state="normal" if operations[mode.get()] == "numeric" else "disabled")
                start_button.configure(state="normal")
                worker_count.configure(state="readonly")
                budget_entry.configure(state="normal")
                control_failure.configure(state="normal")
                if kind == "error":
                    status.configure(text=value, fg=palette.warning)
                else:
                    state["report"] = value
                    for s in value["shards"]:
                        worker = s["worker"] if s["worker"] == s["slot"] else f"{s['slot']} → {s['worker']}"
                        checked = f"{len(s['checked_indices'])}/{s['last'] - s['first'] + 1}"
                        board.item(str(s["slot"]), values=(s["slot"], worker, s["pid"],
                                                           f"{s['first']}–{s['last']}", s["ms"],
                                                           s["root"][:16] + "…", checked, coin(s["payout_atoms"])))
                    if value["reassigned"]:
                        recovery = "Переназначены блоки: " + ", ".join(
                            f"{item['slot']} ({item['from_worker']} → {item['to_worker']})"
                            for item in value["reassigned"]
                        ) + "."
                    else:
                        recovery = f"Все процессы пересекались по времени: {value['all_overlap_ms']} мс."
                    receipt = value["settlement"]
                    mark_stage("settle", f"Блок {receipt['height']}")
                    if value["operation"] == "numeric":
                        totals = value["summary"]
                        count_text = str(value["verified"]) if value["verification"] == "VP1" else f"{value['verified']}/{value['items']}"
                        result_caption = (f"Строк сверено: {count_text}. Чисел: {totals['cells']}. "
                                          f"Сумма: {totals['sum']}. Сумма квадратов: {totals['sumsq']}.")
                    elif value["verification"] == "VP2":
                        result_caption = f"Метки в выборке совпали: {value['verified']}/{value['items']}."
                    else:
                        result_caption = f"Совпали все {value['verified']} меток."
                    status.configure(text=(
                        f"{result_caption}\n"
                        f"Обработка: {value['parallel_ms']} мс · пересчёт: {value['verification_ms']} мс.\n"
                        f"{recovery}\n"
                        f"Выплачено майнерам {coin(receipt['paid_atoms'])} тестовых VCT. "
                        f"Хеш расчёта: {receipt['transaction'][:16]}…"
                    ), fg=palette.positive)
                    download.configure(state="normal")
        root.after(100, poll)

    def close():
        if state["running"]:
            status.configure(text="Прогон ещё выполняется.", fg=palette.muted)
        else:
            root.destroy()

    mode_control = ttk.Combobox(sources, values=tuple(operations), textvariable=mode, state="readonly", width=26)
    mode_control.pack(side="left", padx=(0, px(8)))
    mode_control.bind("<<ComboboxSelected>>", change_mode)
    choose_button = ttk.Button(sources, text="Выбрать изображения", command=choose)
    choose_button.pack(side="left", padx=(0, px(8)))
    sample_button = ttk.Button(sources, text="Открыть пример CSV", state="disabled",
                               command=lambda: show_source((model.parent / "example-numbers.csv",)))
    sample_button.pack(side="left")
    verification_control = ttk.Combobox(controls, values=tuple(verifications), textvariable=verification,
                                        state="readonly", width=24)
    verification_control.pack(side="left", padx=(0, px(12)))
    if sys.platform == "win32":
        add_window_controls(root, header_actions, (header, mark_label, heading, title_label, subtitle_label),
                            close, palette, px)
    demo_button = ttk.Button(header_actions, text="Сценарий защиты", command=prepare_demo)
    demo_button.pack(anchor="e", pady=(px(5), 0))
    ttk.Label(controls, text="Исполнители").pack(side="left", padx=(0, px(5)))
    worker_count = ttk.Combobox(controls, values=("2", "3", "4"), textvariable=count, state="readonly", width=4)
    worker_count.pack(side="left")
    control_failure = ttk.Checkbutton(controls, text="Сымитировать отказ", variable=fail)
    control_failure.pack(side="left", padx=(px(10), 0))
    ttk.Label(controls, text="Бюджет VCT").pack(side="left", padx=(px(10), px(5)))
    budget_entry = ttk.Entry(controls, textvariable=budget, width=6)
    budget_entry.pack(side="left")
    start_button = ttk.Button(controls, text="Запустить", command=execute, style="Launch.TButton")
    start_button.pack(side="right")
    download = ttk.Button(results_header, text="CSV", command=save, state="disabled")
    download.pack(side="right")
    root.protocol("WM_DELETE_WINDOW", close)
    root.after(100, poll)
    if sys.platform == "win32":
        use_client_header(root, palette.background, palette.line)
    from .pilot_splash import show_startup

    show_startup(root, MARK_ASSETS / "quorvane-mark-256.png", palette, DEMO_FONT, px)
    root.deiconify()
    root.mainloop()
