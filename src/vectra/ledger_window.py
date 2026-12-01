"""Read-only wallet, transfers and blocks for a selected local run."""
import json
import tkinter as tk
from tkinter import ttk


JOB_STATUS = {
    "OPEN": "Открыта", "ASSIGNED": "Назначена", "COMMITTED": "Результат зафиксирован",
    "CHALLENGED": "Запрошена проверка", "RESPONDED": "Ответ получен", "VERIFIED": "Проверена",
    "SETTLED": "Оплачена", "CANCELLED": "Отменена", "REJECTED": "Отклонена", "EXPIRED": "Истекла",
}


def table(parent, columns):
    container = ttk.Frame(parent)
    container.pack(fill="both", expand=True)
    identifiers = [column[0] for column in columns]
    tree = ttk.Treeview(container, columns=identifiers, show="headings", selectmode="browse", height=6)
    scroll = ttk.Scrollbar(container, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    tree.pack(side="left", fill="both", expand=True)
    for identity, label, width, anchor in columns:
        tree.heading(identity, text=label, anchor=anchor)
        tree.column(identity, width=width, anchor=anchor)
    return tree


def attach_details(tree, action):
    def open_selection(_event=None):
        selection = tree.selection()
        if selection:
            action(selection[0])

    tree.bind("<Double-1>", open_selection)
    tree.bind("<Return>", open_selection)
    children = tree.get_children()
    if children:
        tree.focus(children[0])
        tree.selection_set(children[0])
    return open_selection


def short(identity):
    return identity[:14] + "…" + identity[-6:]


def show_ledger(app, ledger, alignment, run_name, coin):
    palette = app.palette
    title = "Кошелёк и блоки" if run_name is not None else "Общий кошелёк"
    window = tk.Toplevel(app.root)
    window.title(f"{title} · VECTRA Genesis")
    window.transient(app.root)
    window.geometry("780x500")
    window.minsize(640, 415)
    window.configure(bg=palette.background)
    wrapper = tk.Frame(window, bg=palette.background, padx=20, pady=16)
    wrapper.pack(fill="both", expand=True)
    app.label(wrapper, title, 19, bold=True, bg=palette.background).pack(anchor="w")
    description = (f"Локальный прогон · {run_name[:19].replace('_', ' · ')}"
                   if run_name is not None else "Общая локальная цепочка · тестовые VCT")
    app.label(wrapper, description, 10,
              color=palette.muted, bg=palette.background).pack(anchor="w", pady=(0, 13))

    notebook = ttk.Notebook(wrapper)
    notebook.pack(fill="both", expand=True)
    balances, transfers, tasks, blocks = [ttk.Frame(notebook, padding=10) for _ in range(4)]
    for tab, title in ((balances, "Балансы"), (transfers, "Операции"), (tasks, "Задания"),
                       (blocks, "Блоки")):
        notebook.add(tab, text=title)

    balance_table = table(balances, [
        ("role", "Роль", 170, "w"), ("address", "Адрес", 248, "w"), ("balance", "Баланс, VCT", 130, "e"),
    ])
    for account_id in sorted(ledger.accounts.keys() | ledger.names.keys(), key=ledger.name):
        atoms = int(ledger.accounts.get(account_id, {}).get("balance", "0"))
        balance_table.insert("", "end", iid=account_id,
                             values=(ledger.name(account_id), short(account_id), coin(atoms)))

    def account_details(account_id):
        atoms = int(ledger.accounts.get(account_id, {}).get("balance", "0"))
        app.details(ledger.name(account_id), [f"Баланс: {coin(atoms)} VCT", f"Адрес\n{account_id}"], window)

    open_account = attach_details(balance_table, account_details)
    ttk.Button(balances, text="Открыть адрес", command=open_account).pack(anchor="e", pady=(10, 0))

    activity_table = table(transfers, [
        ("height", "Блок", 55, "center"), ("kind", "Операция", 92, "w"),
        ("from", "Отправитель", 145, "w"), ("to", "Получатель", 155, "w"),
        ("amount", "Бюджет / сумма, VCT", 150, "e"),
    ])
    activity = {item["id"]: item for item in ledger.activity}
    for item in activity.values():
        label = "Перевод" if item["kind"] == "TRANSFER" else "Расчёт"
        recipient = ledger.name(item["to"]) if item["kind"] == "TRANSFER" else "Участники задачи"
        activity_table.insert("", "end", iid=item["id"],
                              values=(item["height"], label, ledger.name(item["from"]),
                                      recipient, coin(item["amount"])))

    def activity_details(identity):
        item = activity[identity]
        lines = [f"Блок: {item['height']}", f"Отправитель\n{item['from']}"]
        if item["kind"] == "TRANSFER":
            title = "Перевод"
            lines.extend([f"Сумма: {coin(item['amount'])} VCT", f"Получатель\n{item['to']}"])
        else:
            title = "Расчёт за задачу"
            receipt = item["receipt"]
            worker = int(receipt["worker_pay"]) + int(receipt["reward"])
            lines.extend([
                f"Бюджет: {coin(item['amount'])} VCT",
                f"Исполнитель: {coin(worker)} VCT, проверяющий: {coin(int(receipt['verifier_pay']))} VCT, "
                f"производитель: {coin(int(receipt['producer_pay']))} VCT",
                f"Выпущено: {coin(int(receipt['reward']))} VCT, "
                f"сожжено: {coin(int(receipt['burn']))} VCT",
                f"Задание\n{item['job']}",
            ])
        app.details(title, lines + [f"Хеш транзакции\n{identity}"], window)

    open_activity = attach_details(activity_table, activity_details)
    ttk.Button(transfers, text="Открыть операцию", command=open_activity).pack(anchor="e", pady=(10, 0))

    task_table = table(tasks, [
        ("height", "Блок", 60, "center"), ("mode", "Проверка", 90, "w"),
        ("status", "Статус", 160, "w"), ("amount", "Бюджет, VCT", 125, "e"),
    ])
    by_job = {job["id"]: job for job in ledger.jobs}
    for identity, job in by_job.items():
        data = job["data"]
        spec = data["spec"]
        task_table.insert("", "end", iid=identity, values=(
            job["height"], spec["mode"], JOB_STATUS.get(data["status"], data["status"]),
            coin(int(spec["price"])),
        ))

    def task_details(identity):
        data = by_job[identity]["data"]
        spec = data["spec"]
        lines = [
            f"Блок создания: {by_job[identity]['height']}",
            f"Статус: {JOB_STATUS.get(data['status'], data['status'])}",
            f"Проверка: {spec['mode']} · {spec['k']} из {spec['n']}",
            f"Бюджет: {coin(int(spec['price']))} VCT",
            f"Задание\n{identity}",
        ]
        if data.get("worker"):
            lines.append(f"Исполнитель\n{data['worker']}")
        if data.get("root"):
            lines.append(f"Корень Меркла\n{data['root']}")
        app.details("Задание", lines, window)

    open_task = attach_details(task_table, task_details)
    ttk.Button(tasks, text="Открыть задание", command=open_task).pack(anchor="e", pady=(10, 0))

    block_table = table(blocks, [
        ("height", "Высота", 85, "center"), ("transactions", "Транзакции", 100, "center"),
        ("hash", "Хеш блока", 305, "w"),
    ])
    by_id = dict(ledger.blocks)
    for identity, block in by_id.items():
        block_table.insert("", "end", iid=identity,
                           values=(block["header"]["height"], len(block["txs"]), short(identity)))

    def block_details(identity):
        block = by_id[identity]
        header = block["header"]
        lines = [
            f"Хеш блока\n{identity}",
            f"Предыдущий блок\n{header['prev']}",
            f"Хеш состояния\n{header['state_root']}",
            f"Производитель\n{header['producer']}",
        ]
        for index, tx in enumerate(block["txs"], 1):
            body = tx["body"]
            lines.append(f"{index}. {body['type']}\n" + json.dumps(body["payload"], indent=2, ensure_ascii=False))
        if not block["txs"]:
            lines.append("В блоке нет транзакций.")
        app.details(f"Блок {header['height']}", lines, window)

    buttons = ttk.Frame(blocks)
    buttons.pack(fill="x", pady=(10, 0))
    open_block = attach_details(block_table, block_details)
    ttk.Button(buttons, text="Открыть блок", command=open_block).pack(side="right")
    if alignment:
        def comparison():
            app.details("Сверка с репликой", [
                f"Общая высота: {alignment['height']}",
                f"Отставание при сверке: {alignment['lag']}",
                f"Хеш блока\n{alignment['block_id']}",
                f"Хеш состояния\n{alignment['state_root']}",
            ], window)

        ttk.Button(buttons, text="Сверка с репликой", command=comparison).pack(side="left")
    window.bind("<Escape>", lambda _: window.destroy())
    return window
