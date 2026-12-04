"""Build the README graphics from the measured numbers.

  make_graphics.py <graphics-data.json> <repo>/docs/img [social-preview.svg]

Writes hero.svg, architecture.svg, foreground.svg, split-steps.svg and copies.svg. Colours are a validated
two-slot categorical pair (blue and orange), each with its dark-mode step; text uses the text inks, never
a series colour. Every number comes from graphics-data.json, whose sources are named in docs/BENCHMARKS.md.
"""
from __future__ import annotations

import json
import pathlib
import sys
from xml.sax.saxutils import escape

FONT = 'system-ui, -apple-system, "Segoe UI", Helvetica, Arial, sans-serif'

STYLE = """
  .surface { fill: #ffffff; }
  .card { fill: #f6f7f9; stroke: #e2e4e8; }
  .ink { fill: #191919; }
  .ink2 { fill: #666666; }
  .grid { stroke: #e7e7e7; }
  .axis { stroke: #c2c2c2; }
  .wire { stroke: #8a8a8a; fill: none; }
  .wirehead { fill: #8a8a8a; }
  .blue { fill: #257de0; }
  .orange { fill: #f47230; }
  .phone { fill: #ffffff; stroke-width: 2; }
  .pblue { stroke: #257de0; }
  .porange { stroke: #f47230; }
  @media (prefers-color-scheme: dark) {
    .surface { fill: #191919; }
    .card { fill: #222222; stroke: #333333; }
    .ink { fill: #efefef; }
    .ink2 { fill: #9c9c9c; }
    .grid { stroke: #303030; }
    .axis { stroke: #474747; }
    .wire { stroke: #8a8a8a; }
    .wirehead { fill: #8a8a8a; }
    .blue { fill: #338ced; }
    .orange { fill: #e76624; }
    .phone { fill: #191919; }
    .pblue { stroke: #338ced; }
    .porange { stroke: #e76624; }
  }
"""


def text(x: float, y: float, s: str, cls: str = "ink", size: int = 14, weight: int = 400, anchor: str = "start") -> str:
    return '<text x="%s" y="%s" class="%s" font-size="%s" font-weight="%s" text-anchor="%s">%s</text>' % (
        x, y, cls, size, weight, anchor, escape(s))


def svg(width: int, height: int, body: list[str], label: str) -> str:
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d" role="img" '
            'aria-label="%s" font-family=\'%s\'>\n<style>%s</style>\n'
            '<rect class="surface" width="%d" height="%d" rx="12"/>\n%s\n</svg>\n') % (
                width, height, width, height, escape(label), FONT, STYLE, width, height, "\n".join(body))


def bar_right(x: float, y: float, w: float, h: float, cls: str, r: int = 4) -> str:
    """Bar from a left baseline: square at the baseline, rounded at the data end."""
    r = int(min(r, w))
    return ('<path class="%s" d="M%.1f %.1f h%.1f a%d %d 0 0 1 %d %d v%.1f a%d %d 0 0 1 -%d %d h-%.1f z"/>'
            % (cls, x, y, w - r, r, r, r, r, h - 2 * r, r, r, r, r, w - r))


def legend(x: float, y: float, entries: list[tuple[str, str]]) -> list[str]:
    out = []
    for cls, label in entries:
        out.append('<rect class="%s" x="%.0f" y="%.0f" width="12" height="12" rx="2"/>' % (cls, x, y - 11))
        out.append(text(x + 18, y, label, "ink2", 13))
        x += 18 + 7.1 * len(label) + 26
    return out


def x_axis(left: float, top: float, plot_w: float, plot_h: float, ticks: list[float], xmax: float, unit: str) -> list[str]:
    out = []
    for tick in ticks:
        x = left + plot_w * tick / xmax
        out.append('<line class="%s" x1="%.1f" y1="%.0f" x2="%.1f" y2="%.0f" stroke-width="1"/>' % (
            "axis" if tick == 0 else "grid", x, top - 6, x, top + plot_h))
        out.append(text(x, top + plot_h + 20, "%g" % tick, "ink2", 12, anchor="middle"))
    out.append(text(left + plot_w / 2, top + plot_h + 44, unit, "ink2", 12, anchor="middle"))
    return out


def foreground(data: dict) -> str:
    d = data["foreground"]
    rows = d["rows"]
    width, left, right = 880, 232, 118
    row_h, top = 62, 116
    plot_w, plot_h = width - left - right, row_h * len(rows)
    b = [text(28, 40, d["title"], size=20, weight=600), text(28, 64, d["caption"], "ink2", 13)]
    b += legend(28, 92, [("orange", d["legend"][0]), ("blue", d["legend"][1])])
    b += x_axis(left, top, plot_w, plot_h, d["ticks"], d["xmax"], "tokens per second")
    for i, row in enumerate(rows):
        y = top + i * row_h
        b.append(text(left - 14, y + 24, row["phone"], "ink", 14, 600, "end"))
        b.append(text(left - 14, y + 41, row["chip"], "ink2", 12, anchor="end"))
        for j, (key, cls) in enumerate((("off", "orange"), ("front", "blue"))):
            w = plot_w * row[key] / d["xmax"]
            by = y + 9 + j * 22          # two 20 px bars with a 2 px gap
            b.append(bar_right(left, by, w, 20, cls))
            label = "%.0f" % row[key]
            b.append(text(left + w + 8, by + 15, label, "ink", 13, 600))
            if key == "front" and row["front"] / row["off"] >= 1.2:
                b.append(text(left + w + 8 + 8.2 * len(label) + 6, by + 15, "×%.1f" % (row["front"] / row["off"]), "ink2", 13))
    height = top + plot_h + 62
    return svg(width, height, b, "Bar chart, tokens per second with the app in the background and in front: " + "; ".join(
        "%s %.0f and %.0f" % (r["phone"], r["off"], r["front"]) for r in rows))


def split(data: dict) -> str:
    d = data["split"]
    rows = d["rows"]
    width, left, right = 880, 300, 90
    row_h, top = 48, 116
    plot_w, plot_h = width - left - right, row_h * len(rows)
    b = [text(28, 40, d["title"], size=20, weight=600), text(28, 64, d["caption"], "ink2", 13)]
    b += legend(28, 92, [("blue", d["legend"][0]), ("orange", d["legend"][1])])
    b += x_axis(left, top, plot_w, plot_h, d["ticks"], d["xmax"], "tokens per second")
    for i, row in enumerate(rows):
        y = top + i * row_h
        b.append(text(left - 14, y + 19, row["label"], "ink", 14, 600, "end"))
        b.append(text(left - 14, y + 36, row["note"], "ink2", 12, anchor="end"))
        w = plot_w * row["value"] / d["xmax"]
        b.append(bar_right(left, y + 12, w, 22, "blue" if row["kind"] == "split" else "orange"))
        b.append(text(left + w + 8, y + 28, ("%.2f" % row["value"]).rstrip("0").rstrip("."), "ink", 14, 600))
    height = top + plot_h + 62
    return svg(width, height, b, "Bar chart of Mistral 7B decode speed: " + "; ".join(
        "%s (%s) %.2f tokens per second" % (r["label"], r["note"], r["value"]) for r in rows))


def copies(data: dict) -> str:
    d = data["copies"]
    rows = d["rows"]
    width, left, right = 880, 300, 120
    row_h, top = 52, 92
    plot_w, plot_h = width - left - right, row_h * len(rows)
    b = [text(28, 40, d["title"], size=20, weight=600), text(28, 64, d["caption"], "ink2", 13)]
    b += x_axis(left, top, plot_w, plot_h, d["ticks"], d["xmax"], "tokens per second, all copies together")
    for i, row in enumerate(rows):
        y = top + i * row_h
        b.append(text(left - 14, y + 22, row["label"], "ink", 14, 600, "end"))
        b.append(text(left - 14, y + 39, row["note"], "ink2", 12, anchor="end"))
        w = plot_w * row["value"] / d["xmax"]
        b.append(bar_right(left, y + 14, w, 22, "blue"))
        b.append(text(left + w + 8, y + 30, row["text"], "ink", 14, 600))
    height = top + plot_h + 62
    return svg(width, height, b, "Bar chart of total tokens per second: " + "; ".join("%s %s" % (r["label"], r["text"]) for r in rows))


def phone(x: float, y: float, line1: str, line2: str, cls: str) -> list[str]:
    w, h = 118, 64
    return ['<rect class="phone %s" x="%.0f" y="%.0f" width="%d" height="%d" rx="10"/>' % (cls, x, y, w, h),
            '<line class="axis" x1="%.0f" y1="%.0f" x2="%.0f" y2="%.0f" stroke-width="2" stroke-linecap="round"/>' % (x + w / 2 - 12, y + 9, x + w / 2 + 12, y + 9),
            text(x + w / 2, y + 33, line1, "ink", 13, 600, "middle"),
            text(x + w / 2, y + 51, line2, "ink2", 12, anchor="middle")]


def arrow(x1: float, y1: float, x2: float, y2: float) -> list[str]:
    """Straight horizontal or vertical connector with a head at (x2, y2)."""
    head = 7
    if y1 == y2:
        sign = 1 if x2 > x1 else -1
        points = "%.1f,%.1f %.1f,%.1f %.1f,%.1f" % (x2, y2, x2 - sign * head, y2 - 4, x2 - sign * head, y2 + 4)
        end = (x2 - sign * head, y2)
    else:
        sign = 1 if y2 > y1 else -1
        points = "%.1f,%.1f %.1f,%.1f %.1f,%.1f" % (x2, y2, x2 - 4, y2 - sign * head, x2 + 4, y2 - sign * head)
        end = (x2, y2 - sign * head)
    return ['<line class="wire" x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke-width="1.5"/>' % (x1, y1, end[0], end[1]),
            '<polygon class="wirehead" points="%s"/>' % points]


def architecture(_: dict) -> str:
    width, height = 880, 566
    b = [text(28, 40, "How the cluster is put together", size=20, weight=600),
         text(28, 64, "One controller on the home network drives every phone over wireless adb. Models run on the phones only.", "ink2", 13)]
    # controller
    cx, cy, cw, ch = 28, 92, 276, 388
    b.append('<rect class="card" x="%d" y="%d" width="%d" height="%d" rx="12" stroke-width="1"/>' % (cx, cy, cw, ch))
    b.append(text(cx + 20, cy + 32, "Controller host", "ink", 16, 600))
    b.append(text(cx + 20, cy + 52, "any Linux box, Python 3.11, adb", "ink2", 12))
    parts = (("Dashboard", "web page and API, port 47832"), ("Balancer", "one request per copy, three strategies"),
             ("Layer planner", "by free memory and measured speed"), ("Watchers", "app, foreground, heat, battery"),
             ("Question switch", "short plain questions to the small model"), ("Fleet registry", "identity, leases, locks per phone"))
    for i, (name, note) in enumerate(parts):
        y = cy + 78 + i * 50
        b.append('<line class="grid" x1="%d" y1="%d" x2="%d" y2="%d" stroke-width="1"/>' % (cx + 20, y, cx + cw - 20, y))
        b.append(text(cx + 20, y + 22, name, "ink", 14, 600))
        b.append(text(cx + 20, y + 39, note, "ink2", 12))
    # the two ways to run a model
    rx, rw = 424, 428
    for title, note, y0, cls, labels in (
            ("Split: one model across phones", "adds up memory · every token crosses every phone", 92, "pblue",
             (("coordinator", "layers 1 to 14"), ("worker", "layers 15 to 25"), ("worker", "layers 26 to 32"))),
            ("Copies: a whole model on each phone", "adds up throughput · the model must fit one phone", 290, "porange",
             (("llama-server", "whole model"), ("llama-server", "whole model"), ("llama-server", "whole model")))):
        b.append('<rect class="card" x="%d" y="%d" width="%d" height="190" rx="12" stroke-width="1"/>' % (rx, y0, rw))
        b.append(text(rx + 20, y0 + 32, title, "ink", 16, 600))
        b.append(text(rx + 20, y0 + 52, note, "ink2", 12))
        for i, (line1, line2) in enumerate(labels):
            px = rx + 20 + i * 135
            b += phone(px, y0 + 78, line1, line2, cls)
            if cls == "pblue" and i:
                b += arrow(px - 17, y0 + 110, px, y0 + 110)
        b.append(text(rx + 20, y0 + 168, "llama.cpp RPC between the phones" if cls == "pblue" else "each phone answers one request at a time", "ink2", 12))
    # controller -> phones
    for y, label in ((187, "adb over Wi-Fi: start, stop, watch"), (385, "HTTP: status, chat requests")):
        b += arrow(cx + cw, y, rx, y)
        b.append(text((cx + cw + rx) / 2, y - 22, label.split(": ")[0], "ink", 12, 600, "middle"))
        b.append(text((cx + cw + rx) / 2, y - 8, label.split(": ")[1], "ink2", 11, anchor="middle"))
    # agent strip
    b.append('<rect class="card" x="28" y="498" width="824" height="44" rx="12" stroke-width="1"/>')
    b.append(text(48, 525, "Agent app on every phone", "ink", 14, 600))
    b.append(text(232, 525, "Bluetooth heartbeat when wireless debugging is gone · optional Wi-Fi Direct link · sensors", "ink2", 12))
    return svg(width, height, b, "Diagram: a controller host with dashboard, balancer, layer planner, watchers and registry drives the "
               "phones over wireless adb and HTTP. A model either runs split across phones over llama.cpp RPC, or as whole copies, "
               "one per phone, behind the balancer. An agent app on each phone sends a Bluetooth heartbeat.")


def hero(data: dict, corner: int = 24) -> str:
    h = data["hero"]
    width, height = 1280, 640
    b = ['<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
         '<stop offset="0" stop-color="#0b1626"/><stop offset="1" stop-color="#0b0b0b"/></linearGradient></defs>',
         '<rect width="%d" height="%d" rx="%d" fill="url(#g)"/>' % (width, height, corner)]
    # a row of nine phone outlines, the rack of the dashboard, behind the title
    for i in range(9):
        x = 842 + i * 44
        fill = 0.10 if i in (1, 2, 7) else 0.05
        b.append('<rect x="%d" y="72" width="34" height="74" rx="8" fill="#338ced" fill-opacity="%.2f" stroke="#338ced" stroke-opacity="0.45"/>' % (x, fill))
        b.append('<rect x="%d" y="%d" width="22" height="4" rx="2" fill="#b6f34a" fill-opacity="0.75"/>' % (x + 6, 132))
    b += ['<rect x="72" y="76" width="56" height="6" rx="3" fill="#338ced"/>',
          '<text x="72" y="128" fill="#9c9c9c" font-size="24" font-weight="600" letter-spacing="2">%s</text>' % escape(h["kicker"]),
          '<text x="72" y="222" fill="#ffffff" font-size="84" font-weight="700">%s</text>' % escape(h["title"]),
          '<text x="72" y="282" fill="#cfd6df" font-size="29">%s</text>' % escape(h["subtitle"])]
    tw, gap, ty = 356, 34, 344
    for i, (value, label, sub) in enumerate(h["tiles"]):
        x = 72 + i * (tw + gap)
        b.append('<rect x="%d" y="%d" width="%d" height="176" rx="18" fill="#ffffff" fill-opacity="0.06" '
                 'stroke="#ffffff" stroke-opacity="0.10"/>' % (x, ty, tw))
        b.append('<text x="%d" y="%d" fill="#ffffff" font-size="64" font-weight="700">%s</text>' % (x + 28, ty + 78, escape(value)))
        b.append('<text x="%d" y="%d" fill="#efefef" font-size="23" font-weight="600">%s</text>' % (x + 28, ty + 118, escape(label)))
        b.append('<text x="%d" y="%d" fill="#9c9c9c" font-size="20">%s</text>' % (x + 28, ty + 148, escape(sub)))
    b.append('<text x="72" y="584" fill="#9c9c9c" font-size="21">%s</text>' % escape(h["footer"]))
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d" role="img" '
            'aria-label="%s" font-family=\'%s\'>\n%s\n</svg>\n') % (
                width, height, width, height, escape(h["title"] + ". " + h["subtitle"]), FONT, "\n".join(b))


def main() -> None:
    data = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
    out = pathlib.Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    for name, build in (("foreground.svg", foreground), ("split-steps.svg", split), ("copies.svg", copies),
                        ("architecture.svg", architecture), ("hero.svg", hero)):
        (out / name).write_bytes(build(data).encode("utf-8"))
        print("wrote", name)
    # Square corners for the repository's social preview, rasterised separately.
    if len(sys.argv) > 3:
        pathlib.Path(sys.argv[3]).write_bytes(hero(data, corner=0).encode("utf-8"))


if __name__ == "__main__":
    main()
