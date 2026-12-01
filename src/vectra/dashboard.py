"""Small desktop front end for the local Genesis demonstration."""
import json
import queue
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from urllib.error import URLError

from .appearance import FONT, PALETTES, load_theme, recolor, save_theme, style_widgets
from .client import Client
from .codec import ATOM, RuleError, parse_test_budget
from .history import finished_runs, log_event
from .image_batch import LABELS, MAX_IMAGES, prepare_images, write_csv
from .ledger_view import open_ledger, open_network
from .ledger_window import show_ledger

TASK_LABELS = ("VP‑1 · Полная проверка", "VP‑2 · Выборочная проверка", "Проверка ошибочного ответа")
TASK_MODES = {"VP‑1 · все результаты": "VP1", "VP‑2 · выборочная проверка": "VP2"}


def loopback_ports():
    with socket.socket() as first, socket.socket() as second:
        for endpoint in (first, second):
            endpoint.bind(("127.0.0.1", 0))
        return first.getsockname()[1], second.getsockname()[1]


def coin(value):
    whole, fraction = divmod(abs(value), ATOM)
    tail = f".{fraction:08d}".rstrip("0") if fraction else ""
    return ("−" if value < 0 else "") + str(whole) + tail


def run_network(session, messages, manual=None, shared=None, files=()):
    try:
        left, right = loopback_ports()
        clients = [Client(f"http://127.0.0.1:{port}") for port in (left, right)]
        state = {"chain_id": None}
        started = time.monotonic()
        log_path = session / "events.jsonl"
        windows_flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        executable = Path(sys.executable)
        if executable.name.lower() == "pythonw.exe":
            executable = executable.with_name("python.exe")
        options = ["--mode", manual[0], "--budget", coin(manual[1])] if manual else [
            "--cases", "vp1,vp2,reject",
        ]
        if shared is not None:
            options.extend(("--network-dir", str(shared)))
        if files:
            manifest = session / "image-batch.json"
            manifest.write_text(json.dumps(prepare_images(files), ensure_ascii=False), encoding="utf-8")
            options.extend(("--image-batch", str(manifest)))
        with log_path.open("wb") as output:
            process = subprocess.Popen(
                [str(executable), "-m", "vectra", "demo", "local", "--dir", str(session / "network"),
                 "--producer-port", str(left), "--replica-port", str(right),
                 *options],
                stdout=output, stderr=subprocess.STDOUT, creationflags=windows_flags,
            )

        problems = []
        with log_path.open("rb") as logs, (session / "heights.jsonl").open("w", encoding="ascii") as samples:
            def read_events():
                while True:
                    cursor = logs.tell()
                    raw = logs.readline()
                    if not raw.endswith(b"\n"):
                        logs.seek(cursor)
                        break
                    line = raw.decode("utf-8", errors="replace").strip()
                    event = log_event(line)
                    if event is not None:
                        if event["event"] == "genesis":
                            state["chain_id"] = event["chain_id"]
                        messages.put(("event", event))
                    elif line:
                        problems.append(line)

            while process.poll() is None:
                read_events()
                if state["chain_id"]:
                    heights = []
                    for client in clients:
                        try:
                            status = client.get("status")
                            height = int(status["height"]) if status["chain_id"] == state["chain_id"] else None
                        except (OSError, URLError, RuleError, ValueError):
                            height = None
                        heights.append(height)
                    if heights[0] is not None:
                        point = (round(time.monotonic() - started), *heights)
                        samples.write(json.dumps(point) + "\n")
                        samples.flush()
                        messages.put(("point", point))
                time.sleep(0.65)
            read_events()

        message = problems[-1] if problems else f"Код завершения: {process.returncode}"
        messages.put(("exit", (process.returncode, message)))
    except (OSError, RuleError, ImportError) as error:
        messages.put(("exit", (1, str(error))))


class Dashboard:
    def __init__(self, root, run_dir):
        self.root = root
        self.run_dir = run_dir
        self.shared = run_dir / "shared-network"
        self.theme = load_theme(run_dir)
        self.palette = PALETTES[self.theme]
        style_widgets(root, self.palette)
        self.messages = queue.Queue()
        self.running = False
        self.points = []
        self.active_row = -1
        self.worker_total = 0
        self.elapsed = None
        self.last_run = None
        self.finished = False
        self.seen_case = {}
        self.job_details = {}
        self.aligned = None

        root.title("VECTRA Genesis")
        root.geometry("940x690")
        root.minsize(760, 665)
        root.configure(bg=self.palette.background)
        root.protocol("WM_DELETE_WINDOW", self.close)

        wrapper = tk.Frame(root, bg=self.palette.background, padx=26, pady=20)
        wrapper.pack(fill="both", expand=True)
        top = tk.Frame(wrapper, bg=self.palette.background)
        top.pack(fill="x")
        brand = tk.Frame(top, bg=self.palette.background)
        brand.pack(side="left")
        self.label(brand, "VECTRA Genesis", 24, bold=True, bg=self.palette.background).pack(anchor="w")
        self.label(brand, "Локальная сеть · тестовые VCT", 11, color=self.palette.muted, bg=self.palette.background).pack(anchor="w")
        actions = tk.Frame(top, bg=self.palette.background)
        actions.pack(side="right")
        self.task_button = tk.Button(
            actions, text="Создать задачу", command=self.show_task_form, font=(FONT, 11, "bold"),
            bg=self.palette.action, fg=self.palette.on_action,
            activebackground=self.palette.action_hover, activeforeground=self.palette.on_action,
            disabledforeground=self.palette.disabled_text, relief="flat", cursor="hand2", padx=12, pady=8,
        )
        self.task_button.pack(side="right")
        self.run_button = tk.Button(
            actions, text="Запустить демо", command=self.start, font=(FONT, 10),
            bg=self.palette.background, fg=self.palette.link, activebackground=self.palette.line, activeforeground=self.palette.text,
            relief="flat", cursor="hand2", padx=8, pady=8,
        )
        self.run_button.pack(side="right", padx=3)
        self.history_button = tk.Button(
            actions, text="История запусков", command=self.show_history, font=(FONT, 10),
            bg=self.palette.background, fg=self.palette.link, activebackground=self.palette.line, activeforeground=self.palette.text,
            relief="flat", cursor="hand2", padx=8, pady=8,
        )
        self.history_button.pack(side="right")

        metrics = tk.Frame(wrapper, bg=self.palette.background)
        metrics.pack(fill="x", pady=(17, 11))
        self.height = self.metric(metrics, 0, "Высота блока")
        self.lag = self.metric(metrics, 1, "Отставание реплики")
        self.total = self.metric(metrics, 2, "Получено исполнителем")

        chart_panel = self.panel(wrapper, padx=16, pady=12)
        chart_panel.pack(fill="both", expand=True)
        chart_header = tk.Frame(chart_panel, bg=self.palette.panel)
        chart_header.pack(fill="x")
        self.label(chart_header, "Высота цепочки", 14, bold=True).pack(side="left")
        self.label(chart_header, "● Производитель", 10, color=self.palette.link).pack(side="right", padx=(14, 0))
        self.label(chart_header, "● Реплика", 10, color=self.palette.positive).pack(side="right")
        self.chart = tk.Canvas(chart_panel, bg=self.palette.panel, height=125, bd=0, highlightthickness=0)
        self.chart.pack(fill="both", expand=True, pady=(3, 0))
        self.chart.bind("<Configure>", lambda _: self.draw())

        results = self.panel(wrapper, padx=16, pady=12)
        results.pack(fill="x", pady=(11, 0))
        self.label(results, "Вычислительные задания", 13, bold=True).pack(anchor="w", pady=(0, 5))
        self.rows = []
        self.detail_buttons = []
        self.row_frames = []
        self.row_titles = []
        for title in TASK_LABELS:
            line = tk.Frame(results, bg=self.palette.panel)
            line.pack(fill="x", pady=(2, 0))
            self.row_frames.append(line)
            title_widget = self.label(line, title, 10, bold=True, width=30)
            title_widget.pack(side="left", anchor="n")
            self.row_titles.append(title_widget)
            detail = tk.Button(line, text="Детали", state="disabled", relief="flat", bg=self.palette.panel, fg=self.palette.link,
                               font=(FONT, 10), command=lambda i=len(self.rows): self.show_job(i))
            detail.pack(side="right", anchor="n")
            self.detail_buttons.append(detail)
            row = self.label(line, "Ожидает запуска", 10, color=self.palette.muted, wraplength=495, justify="left")
            row.pack(side="left", fill="x", expand=True)
            self.rows.append(row)
        results.bind("<Configure>", self.wrap_results)
        footer = tk.Frame(wrapper, bg=self.palette.background)
        footer.pack(fill="x", pady=(10, 0))
        footer_actions = tk.Frame(footer, bg=self.palette.background)
        footer_actions.pack(side="right")
        self.theme_button = self.link_button(footer_actions, self.theme_caption(), self.toggle_theme)
        self.theme_button.pack(side="right")
        self.ledger_button = self.link_button(footer_actions, "Кошелёк и блоки", self.show_ledger)
        self.ledger_button.configure(state="disabled")
        self.ledger_button.pack(side="right", padx=(0, 8))
        self.shared_button = self.link_button(footer_actions, "Общий кошелёк", self.show_shared)
        self.shared_button.pack(side="right", padx=(0, 8))
        self.update_shared_button()
        self.status = self.label(footer, "Готово к запуску", 10, color=self.palette.muted, bg=self.palette.background,
                                 wraplength=760, justify="left")
        self.status.pack(side="left", fill="x", expand=True)
        footer.bind("<Configure>", lambda event: self.status.configure(
            wraplength=max(220, event.width - footer_actions.winfo_reqwidth() - 12)))
        self.restore()
        self.poll_id = root.after(100, self.drain)
        root.bind("<Destroy>", self.stop_polling, add="+")

    def label(self, parent, text, size, bold=False, color=None, bg=None, **kwargs):
        color = color or self.palette.text
        bg = bg or self.palette.panel
        return tk.Label(parent, text=text, font=(FONT, size, "bold" if bold else "normal"),
                        fg=color, bg=bg, anchor="w", **kwargs)

    def panel(self, parent, **options):
        return tk.Frame(parent, bg=self.palette.panel, highlightthickness=1,
                        highlightbackground=self.palette.line, **options)

    def link_button(self, parent, title, command):
        return tk.Button(parent, text=title, command=command, relief="flat", cursor="hand2",
                         bg=self.palette.background, fg=self.palette.link,
                         disabledforeground=self.palette.disabled_text, activebackground=self.palette.line,
                         activeforeground=self.palette.text, font=(FONT, 10), padx=4, pady=4)

    def primary_button(self, parent, title, command):
        return tk.Button(parent, text=title, command=command, relief="flat", cursor="hand2",
                         bg=self.palette.action, fg=self.palette.on_action,
                         activebackground=self.palette.action_hover, activeforeground=self.palette.on_action,
                         font=(FONT, 10, "bold"), padx=14, pady=7)

    def theme_caption(self):
        return "Светлая тема" if self.theme == "dark" else "Тёмная тема"

    def toggle_theme(self):
        previous = self.palette
        self.theme = "light" if self.theme == "dark" else "dark"
        self.palette = PALETTES[self.theme]
        style_widgets(self.root, self.palette)
        recolor(self.root, previous, self.palette)
        self.theme_button.configure(text=self.theme_caption())
        self.draw()
        try:
            save_theme(self.run_dir, self.theme)
        except OSError:
            self.status.configure(text="Тема изменена. Настройку не удалось сохранить.",
                                  fg=self.palette.warning)

    def metric(self, parent, column, title):
        parent.grid_columnconfigure(column, weight=1, uniform="metrics")
        box = self.panel(parent, padx=15, pady=10)
        box.grid(row=0, column=column, sticky="ew", padx=(0 if column == 0 else 5, 0 if column == 2 else 5))
        self.label(box, title, 10, color=self.palette.muted).pack(anchor="w")
        value = self.label(box, "—", 19, bold=True)
        value.pack(anchor="w")
        return value

    def reset(self):
        self.active_row = -1
        self.worker_total = 0
        self.points.clear()
        self.finished = False
        self.seen_case.clear()
        self.job_details.clear()
        self.aligned = None
        self.elapsed = None
        self.task_rows()
        for value in (self.height, self.lag, self.total):
            value.configure(text="—")
        for row in self.rows:
            row.configure(text="Ожидает запуска", fg=self.palette.muted)
        for button in self.detail_buttons:
            button.configure(state="disabled")
        self.ledger_button.configure(state="disabled")
        self.draw()

    def task_rows(self, mode=None):
        for index, frame in enumerate(self.row_frames):
            if mode and index > 0:
                frame.pack_forget()
            else:
                frame.pack(fill="x", pady=(2, 0))
            title = TASK_LABELS[index]
            if mode and index == 0:
                title = TASK_LABELS[0 if mode == "VP1" else 1]
            self.row_titles[index].configure(text=title)

    def wrap_results(self, event):
        for row in self.rows:
            row.configure(wraplength=max(170, event.width - 325))

    def details(self, title, lines, parent=None, export=None):
        parent = parent or self.root
        window = tk.Toplevel(parent)
        window.title(title)
        window.geometry("680x370")
        window.transient(parent)
        window.configure(bg=self.palette.panel)
        if export is not None:
            self.primary_button(window, "Сохранить CSV", export).pack(side="bottom", anchor="e", padx=16, pady=10)
        text = tk.Text(window, bg=self.palette.panel, fg=self.palette.text, wrap="char", font=(FONT, 11),
                       padx=18, pady=12, bd=0, highlightthickness=0,
                       selectbackground=self.palette.selection, selectforeground=self.palette.text)
        scroll = ttk.Scrollbar(window, command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        text.pack(fill="both", expand=True)
        text.insert("1.0", "\n\n".join(lines))
        text.configure(state="disabled")
        text.focus_set()
        window.bind("<Escape>", lambda _: window.destroy())

    def show_job(self, row_number):
        event = self.job_details[row_number]
        lines = [
            f"Бюджет заказа: {coin(event.get('price_atoms', 100 * ATOM))} VCT",
            f"Высота коммита: {event['commit_height']}    Высота запроса: {event['challenge_height']}",
            "Индексы проверки: " + ", ".join(map(str, event["indices"])),
        ]
        if event["receipt"]:
            receipt = event["receipt"]
            lines.append(f"Выпущено {coin(int(receipt['reward']))} VCT · "
                         f"сожжено {coin(int(receipt['burn']))} VCT")
        if event["sample"]:
            sample = event["sample"]
            lines.append(f"Пример {sample['index']}: ожидаемый класс {sample['expected']}, "
                         f"полученный класс {sample['actual']}")
        lines.extend([f"Вердикт: {event['status']} ({event['reason']})",
                      "Идентификатор задания\n" + event["job_id"],
                      "Корень Меркла\n" + event["merkle_root"],
                      "Хеш результата\n" + event["result_hash"]])
        if "compute_ms" in event:
            lines.append(f"Вычисление на CPU: {event['compute_ms']:.3f} мс")
        if "verification_ms" in event:
            lines.append(f"Проверка с загрузкой данных: {event['verification_ms']:.3f} мс")
        export = None
        if "image_names" in event:
            checked = set(event["indices"])
            report = [f"{name}  ·  {LABELS[value]}  ·  {'пересчитано' if i in checked else 'вне выборки'}"
                      for i, (name, value) in enumerate(zip(event["image_names"], event["image_values"]))]
            lines.insert(0, "Метки по яркости\n" + "\n".join(report))
            export = lambda: self.export_images(event)
        self.details("Детали задания", lines, export=export)

    def export_images(self, event):
        destination = filedialog.asksaveasfilename(
            parent=self.root, title="Сохранить метки изображений",
            initialfile="vectra-images.csv", defaultextension=".csv", filetypes=[("CSV", "*.csv")],
        )
        if destination:
            try:
                write_csv(Path(destination), event)
            except OSError as error:
                messagebox.showerror("Экспорт CSV", str(error), parent=self.root)

    def show_ledger(self):
        if not self.finished or self.last_run is None:
            return
        try:
            ledger = open_ledger(self.last_run, self.job_details.values())
        except (OSError, sqlite3.Error, ValueError, KeyError):
            messagebox.showinfo("Кошелёк и блоки", "База цепочки для этого прогона недоступна.",
                                parent=self.root)
            return
        show_ledger(self, ledger, self.aligned, self.last_run.name, coin)

    def update_shared_button(self):
        available = not self.running and (self.shared / "producer.sqlite").is_file()
        self.shared_button.configure(state="normal" if available else "disabled")

    def show_shared(self):
        try:
            ledger = open_network(self.shared)
        except (OSError, sqlite3.Error, ValueError, KeyError):
            messagebox.showinfo("Общий кошелёк", "Запусти задачу, чтобы открыть общую сеть.",
                                parent=self.root)
            return
        show_ledger(self, ledger, None, None, coin)

    def restore(self):
        records = finished_runs(self.run_dir)
        if records:
            self.open_record(records[0])

    def open_record(self, record):
        self.reset()
        self.last_run = record.directory
        for point in record.points():
            self.point(*point)
        for event in record.events:
            self.event(event)
        self.status.configure(text=f"{record.title}   {self.status.cget('text')}")
        self.draw()

    def show_history(self):
        records = finished_runs(self.run_dir)
        if not records:
            messagebox.showinfo("История запусков", "Здесь появятся завершённые прогоны.",
                                parent=self.root)
            return

        window = tk.Toplevel(self.root)
        window.title("История запусков")
        window.geometry("590x355")
        window.minsize(520, 280)
        window.transient(self.root)
        window.configure(bg=self.palette.background)
        section = tk.Frame(window, bg=self.palette.background, padx=18, pady=15)
        section.pack(fill="both", expand=True)
        self.label(section, "История запусков", 16, bold=True, bg=self.palette.background).pack(anchor="w", pady=(0, 9))
        grid = tk.Frame(section, bg=self.palette.background)
        grid.pack(fill="both", expand=True)
        listing = ttk.Treeview(grid, columns=("date", "type", "duration", "height"), show="headings",
                               selectmode="browse", height=7)
        for key, title, width in (
            ("date", "Дата запуска", 168), ("type", "Сценарий", 112),
            ("duration", "Длительность", 105), ("height", "Высота блока", 105),
        ):
            listing.heading(key, text=title)
            listing.column(key, width=width, anchor="w" if key == "date" else "center")
        scrollbar = ttk.Scrollbar(grid, orient="vertical", command=listing.yview)
        listing.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        listing.pack(side="left", fill="both", expand=True)
        for index, record in enumerate(records):
            listing.insert("", "end", iid=str(index),
                           values=(record.title, record.kind, f"{record.duration} с", record.height))
        selected = next((i for i, record in enumerate(records) if record.directory == self.last_run), 0)
        listing.selection_set(str(selected))
        listing.focus(str(selected))
        listing.see(str(selected))

        def open_selected(_event=None):
            selection = listing.selection()
            if selection:
                self.open_record(records[int(selection[0])])
                window.destroy()

        self.primary_button(section, "Открыть прогон", open_selected).pack(anchor="e", pady=(10, 0))
        listing.bind("<Double-1>", open_selected)
        listing.bind("<Return>", open_selected)
        window.bind("<Escape>", lambda _: window.destroy())
        window.grab_set()
        listing.focus_set()

    def show_task_form(self):
        window = tk.Toplevel(self.root)
        window.title("Создать задачу")
        window.transient(self.root)
        window.resizable(False, False)
        window.configure(bg=self.palette.background)
        form = tk.Frame(window, bg=self.palette.background, padx=22, pady=19)
        form.pack(fill="both", expand=True)
        self.label(form, "Создать задачу", 17, bold=True, bg=self.palette.background).pack(anchor="w")
        self.label(form, "Метки по яркости · общий кошелёк", 10, color=self.palette.muted,
                   bg=self.palette.background).pack(anchor="w", pady=(2, 10))
        selected_files = []
        source = self.label(form, "Встроенные 32 изображения", 10, bg=self.palette.background)
        source.pack(anchor="w")
        choices = tk.Frame(form, bg=self.palette.background)
        choices.pack(fill="x", pady=(2, 11))

        def choose_files():
            paths = filedialog.askopenfilenames(parent=window, title="Выбрать изображения",
                                                filetypes=[("PNG и JPEG", "*.png *.jpg *.jpeg")])
            if paths:
                selected_files[:] = [Path(path) for path in paths]
                source.configure(text=f"Выбрано файлов: {len(selected_files)}")

        def use_sample():
            selected_files.clear()
            source.configure(text="Встроенные 32 изображения")

        self.link_button(choices, "Выбрать PNG / JPEG", choose_files).pack(side="left")
        self.link_button(choices, "Встроенный набор", use_sample).pack(side="left", padx=(12, 0))
        self.label(form, "Режим проверки", 10, bold=True, bg=self.palette.background).pack(anchor="w")
        mode = tk.StringVar(value=list(TASK_MODES)[1])
        ttk.Combobox(form, textvariable=mode, values=list(TASK_MODES),
                     state="readonly", width=36).pack(fill="x", pady=(3, 11))
        self.label(form, "Бюджет, VCT", 10, bold=True, bg=self.palette.background).pack(anchor="w")
        budget = ttk.Entry(form)
        budget.insert(0, "100")
        budget.pack(fill="x", pady=(3, 0))
        error_label = self.label(form, "", 9, color=self.palette.warning, bg=self.palette.background, wraplength=360, justify="left")
        error_label.pack(fill="x", pady=(4, 0))

        def submit(_event=None):
            try:
                amount = parse_test_budget(budget.get())
            except RuleError:
                error_label.configure(text="Введи сумму от 0,00000001 до 10 000 VCT, до 8 знаков после запятой.")
                budget.focus_set()
                return
            chosen = TASK_MODES[mode.get()]
            if len(selected_files) > MAX_IMAGES or (len(selected_files) == 1 and chosen == "VP2"):
                error_label.configure(text="Лимит — 32 файла. Выборочная проверка требует хотя бы два.")
                return
            window.destroy()
            self.start((chosen, amount), tuple(selected_files))

        self.primary_button(form, "Создать и выполнить", submit).pack(anchor="e", pady=(11, 0))
        window.bind("<Return>", submit)
        window.bind("<Escape>", lambda _: window.destroy())
        window.grab_set()
        budget.focus_set()
        budget.select_range(0, "end")

    def start(self, manual=None, files=()):
        if self.running:
            return
        now = datetime.now().strftime("%Y-%m-%d_%H-%M-%S_%f")
        self.last_run = self.run_dir / now
        try:
            self.last_run.mkdir(parents=True)
        except OSError as error:
            self.status.configure(text=f"Не удалось создать каталог запуска. {error}", fg=self.palette.warning)
            return
        self.reset()
        if manual:
            self.task_rows(manual[0])
        self.running = True
        self.update_shared_button()
        self.run_button.configure(state="disabled")
        self.task_button.configure(state="disabled", bg=self.palette.disabled)
        self.history_button.configure(state="disabled")
        self.status.configure(text="Подготавливаю изображения…" if files else
                              "Запускаю производителя, реплику и исполнителя…", fg=self.palette.muted)
        shared = self.shared if manual else None
        threading.Thread(target=run_network, args=(self.last_run, self.messages, manual, shared, files),
                         daemon=True).start()

    def close(self):
        if self.running and not messagebox.askyesno(
            "Закрыть окно?",
            "Запуск завершится в фоне. При следующем открытии можно увидеть итог.",
            parent=self.root,
        ):
            return
        self.root.destroy()

    def stop_polling(self, event):
        if event.widget is self.root:
            self.root.after_cancel(self.poll_id)

    def drain(self):
        changed = False
        while True:
            try:
                kind, value = self.messages.get_nowait()
            except queue.Empty:
                break
            if kind == "event":
                self.event(value)
            elif kind == "point":
                self.point(*value)
                changed = True
            elif kind == "exit":
                code, message = value
                self.running = False
                self.update_shared_button()
                self.run_button.configure(state="normal")
                self.task_button.configure(state="normal", bg=self.palette.action)
                self.history_button.configure(state="normal")
                if code:
                    if message.startswith("VECTRA:"):
                        message = message.removeprefix("VECTRA:").strip()
                    if message == "Insufficient balance for this job budget":
                        message = "Недостаточно тестовых VCT в общем кошельке."
                    if message == "This local chain is already running":
                        message = "Общая сеть уже выполняет задачу. Дождись её завершения."
                    self.status.configure(text=f"Запуск остановился. {message}", fg=self.palette.warning)
        if changed:
            self.draw()
        self.poll_id = self.root.after(100, self.drain)

    def point(self, second, lead, replica):
        if self.points and self.points[-1][0] == second:
            self.points[-1] = second, lead, replica
        else:
            self.points.append((second, lead, replica))
        self.height.configure(text=str(lead))
        if replica is not None:
            self.lag.configure(text=f"{max(0, lead - replica)} бл.")

    def event(self, event):
        kind = event["event"]
        if kind == "session_started":
            self.task_rows(event.get("mode") if event.get("run_type") == "manual" else None)
        elif kind == "joined":
            self.status.configure(text="Реплика подключена. Жду первых блоков.", fg=self.palette.muted)
        elif kind == "recovering":
            self.status.configure(text="Завершаю прерванные задачи предыдущего запуска.",
                                  fg=self.palette.muted)
        elif kind == "transfer":
            self.status.configure(text="Подписанный перевод 10 VCT подтверждён.", fg=self.palette.muted)
        elif kind == "job_created":
            self.active_row += 1
            if self.active_row >= len(self.rows):
                return
            self.seen_case[event["job_id"]] = self.active_row
            price = coin(event.get("price_atoms", 100 * ATOM))
            self.rows[self.active_row].configure(text=f"Задача в блоке {event['height']} · бюджет {price} VCT",
                                                 fg=self.palette.link)
        elif kind == "job_stage":
            row_number = self.seen_case.get(event["job_id"])
            stage = {"COMMITTED": "Результат зафиксирован", "CHALLENGED": "Проверяющий запросил данные"}
            if row_number is not None and event["stage"] in stage:
                self.rows[row_number].configure(text=f"{stage[event['stage']]} · блок {event['height']}", fg=self.palette.link)
        elif kind == "job_final":
            row_number = self.seen_case.get(event["job_id"])
            if row_number is None:
                return
            self.job_details[row_number] = event
            self.detail_buttons[row_number].configure(state="normal")
            row = self.rows[row_number]
            if event["status"] == "SETTLED":
                receipt = event["receipt"]
                worker = int(receipt["worker_pay"]) + int(receipt["reward"])
                self.worker_total += worker
                self.total.configure(text=f"{coin(self.worker_total)} VCT")
                row.configure(text=(f"Принято · проверено {len(event['indices'])}/{event.get('item_count', 32)}"
                                    f" · исполнитель +{coin(worker)} VCT"
                                    f" · проверяющий +{coin(int(receipt['verifier_pay']))}"
                                    f" · производитель +{coin(int(receipt['producer_pay']))}"), fg=self.palette.positive)
            else:
                refund = coin(event.get("price_atoms", 100 * ATOM))
                row.configure(text=f"Отклонено · заказчику возвращено {refund} VCT", fg=self.palette.warning)
        elif kind == "job_timing":
            row_number = self.seen_case.get(event["job_id"])
            if row_number in self.job_details:
                self.job_details[row_number]["compute_ms"] = event["compute_ms"]
        elif kind == "replica_aligned":
            self.aligned = event
            height = int(event["height"])
            lag = int(event["lag"])
            if self.points:
                self.point(self.points[-1][0], height + lag, height)
            else:
                self.height.configure(text=str(height + lag))
                self.lag.configure(text=f"{lag} бл.")
            self.status.configure(text=f"Цепочки совпали на высоте {height}.", fg=self.palette.positive)
            self.draw()
        elif kind == "local_complete":
            self.finished = True
            self.ledger_button.configure(state="normal")
            self.elapsed = round(event["duration_seconds"])
            previous = self.status.cget("text")
            self.status.configure(text=f"{previous}  Запуск завершён за {self.elapsed} с.", fg=self.palette.positive)

    def draw(self):
        canvas = self.chart
        canvas.delete("all")
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width < 60 or height < 60:
            return
        x0, y0, x1, y1 = 34, height - 25, width - 15, 12
        if not self.points:
            text = "Замеры высоты для этого прогона отсутствуют" if self.finished else "Запусти демо, чтобы увидеть блоки"
            canvas.create_text(width / 2, height / 2, text=text, fill=self.palette.muted, font=(FONT, 11))
            return
        xmax = max(10, self.points[-1][0])
        peak = max(4, max(sample[1] for sample in self.points))
        ymax = ((peak + 3) // 4) * 4
        for index in range(5):
            y = y0 - (y0 - y1) * index / 4
            canvas.create_line(x0, y, x1, y, fill=self.palette.line)
            canvas.create_text(x0 - 8, y, anchor="e", text=str(ymax * index // 4),
                               fill=self.palette.muted, font=(FONT, 9))
        for index in range(5):
            x = x0 + (x1 - x0) * index / 4
            label = round(xmax * index / 4)
            canvas.create_text(x, y0 + 14, text=f"{label} с", fill=self.palette.muted, font=(FONT, 9))
        for data_index, color, dash in ((1, self.palette.link, None), (2, self.palette.positive, (5, 4))):
            coords = []
            for sample in self.points:
                if sample[data_index] is None:
                    continue
                x = x0 + (x1 - x0) * sample[0] / xmax
                y = y0 - (y0 - y1) * sample[data_index] / ymax
                if coords:
                    coords.extend([x, coords[-1]])
                coords.extend([x, y])
            if len(coords) > 2:
                canvas.create_line(*coords, fill=color, width=2, dash=dash)
            elif coords:
                x, y = coords
                canvas.create_oval(x - 2, y - 2, x + 2, y + 2, fill=color, outline="")


def launch(run_dir):
    root = tk.Tk()
    Dashboard(root, run_dir)
    root.mainloop()
