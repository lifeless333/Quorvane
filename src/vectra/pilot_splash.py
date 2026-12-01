"""Short startup animation for the Quorvane demo window."""

from time import perf_counter
import tkinter as tk

from PIL import Image, ImageChops, ImageTk


def phase(elapsed, start, end):
    return max(0.0, min(1.0, (elapsed - start) / (end - start)))


def show_startup(root, mark_path, palette, family, px):
    size = max(1, px(132))
    with Image.open(mark_path) as source:
        mark = source.convert("RGB").resize((size, size), Image.Resampling.LANCZOS)
    silhouette = mark.getchannel("G").point(lambda value: min(255, value * 2))
    black = Image.new("RGB", mark.size, palette.background)
    mint = Image.new("RGB", mark.size, "#d8ffe0")
    half_band = size * 0.22
    stripe = Image.new("L", (2 * size, 1))
    stripe.putdata([round(210 * max(0.0, 1 - abs(x - size) / half_band)) for x in range(2 * size)])
    stripe = stripe.resize((2 * size, size), Image.Resampling.NEAREST)
    word_rgb = tuple(bytes.fromhex(palette.text[1:]))
    line_rgb = tuple(bytes.fromhex(palette.action[1:]))

    screen = tk.Canvas(root, name="startup", bg=palette.background, highlightthickness=0)
    screen.place(relwidth=1, relheight=1)
    logo = screen.create_image(0, 0)
    wordmark = screen.create_text(0, 0, text="Quorvane", font=(family, 27, "bold"))
    trace = screen.create_line(0, 0, 0, 0, width=max(1, px(2)), capstyle="round")
    started = perf_counter()
    pending = None

    def tint(rgb, amount):
        return "#" + "".join(f"{round(channel * amount):02x}" for channel in rgb)

    def finish(_event=None):
        if pending is not None:
            screen.after_cancel(pending)
        screen.destroy()
        return "break"

    def draw():
        nonlocal pending
        pending = None
        elapsed = perf_counter() - started
        if elapsed >= 2.05:
            finish()
            return

        center = screen.winfo_width() // 2
        middle = screen.winfo_height() // 2 - px(35)
        offset = (1 - phase(elapsed, 0, 0.65)) ** 3
        fade = 1 - phase(elapsed, 1.79, 2.05)
        glow = phase(elapsed, 0, 0.36) * fade
        sweep = phase(elapsed, 0.63, 1.47)
        logo_frame = mark
        if 0 < sweep < 1:
            travel = -half_band + sweep * (1.48 * size + 2 * half_band)
            band = stripe.transform(mark.size, Image.Transform.AFFINE,
                                    (1, 0.48, size - travel, 0, 1, 0),
                                    Image.Resampling.BILINEAR)
            logo_frame = Image.composite(mint, mark, ImageChops.multiply(band, silhouette))
        screen.image = ImageTk.PhotoImage(Image.blend(black, logo_frame, glow), master=screen)
        screen.itemconfigure(logo, image=screen.image)
        screen.coords(logo, center - px(105) * offset, middle + px(16) * offset)

        screen.coords(wordmark, center, middle + px(89))
        screen.itemconfigure(wordmark, fill=tint(word_rgb, phase(elapsed, 0.24, 0.68) * fade))
        reach = phase(elapsed, 0.42, 1.72) * px(82)
        screen.coords(trace, center - reach, middle + px(121), center + reach, middle + px(121))
        screen.itemconfigure(trace, fill=tint(line_rgb, 0.55 * fade))
        pending = screen.after(16, draw)

    screen.bind("<Button-1>", finish)
    screen.bind("<Escape>", finish)
    screen.focus_set()
    pending = screen.after_idle(draw)
