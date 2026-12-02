"""Write site/preview.svg and site/favicon.svg (run on ms1 in the LabMon repo).

Presentation attributes only (no style attributes or <style>), so the images
pass a strict Content-Security-Policy. All names and numbers are fictional.
"""
import math
from pathlib import Path

BG, SURFACE, SURFACE2, LINE = "#0f1114", "#16191d", "#1c2025", "#262b31"
TEXT, TEXT2, TEXT3, ACCENT, OK, IDLE = "#e7e9ec", "#a4abb4", "#727a84", "#6cb6ff", "#3fb950", "#6e7681"
SANS = 'system-ui, -apple-system, Segoe UI, Roboto, sans-serif'
MONO = 'ui-monospace, SFMono-Regular, Menlo, monospace'


def text(x, y, value, size=14, fill=TEXT, weight=400, family=SANS, anchor="start"):
    return (f'<text x="{x}" y="{y}" font-family="{family}" font-size="{size}" font-weight="{weight}" '
            f'fill="{fill}" text-anchor="{anchor}">{value}</text>')


def panel(x, y, w, h):
    return f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" fill="{SURFACE}" stroke="{LINE}"/>'


def node_card(x, y, name, role, meters, services):
    parts = [panel(x, y, 226, 176), text(x + 18, y + 32, name, 15, TEXT, 700, MONO),
             f'<rect x="{x + 148}" y="{y + 16}" width="62" height="22" rx="11" fill="{SURFACE2}"/>',
             f'<circle cx="{x + 160}" cy="{y + 27}" r="4" fill="{OK}"/>', text(x + 169, y + 32, "Healthy", 12, OK, 600),
             text(x + 18, y + 56, role, 12.5, TEXT3)]
    for row, (label, value) in enumerate(meters):
        cy = y + 86 + row * 24
        parts += [text(x + 18, cy + 4, label, 12.5, TEXT2),
                  f'<rect x="{x + 84}" y="{cy - 3}" width="92" height="6" rx="3" fill="{SURFACE2}"/>',
                  f'<rect x="{x + 84}" y="{cy - 3}" width="{round(0.92 * value, 1)}" height="6" rx="3" fill="{OK}"/>',
                  text(x + 208, cy + 4, f"{value}%", 12.5, TEXT, 500, anchor="end")]
    parts += [f'<line x1="{x + 18}" y1="{y + 150}" x2="{x + 208}" y2="{y + 150}" stroke="{LINE}"/>',
              text(x + 18, y + 168, f"{services} running", 12, TEXT3), text(x + 208, y + 168, "just now", 12, TEXT3, anchor="end")]
    return "".join(parts)


def chart(x, y, w, h):
    points = []
    for i in range(97):
        value = 22 + 9 * math.sin(i / 7) + 6 * math.sin(i / 2.3) + (14 if 60 <= i <= 68 else 0)
        points.append((x + i * w / 96, y + h - value / 60 * h))
    line = "M" + " L".join(f"{px:.1f},{py:.1f}" for px, py in points)
    area = f"{line} L{x + w:.1f},{y + h} L{x},{y + h} Z"
    return (f'<path d="{area}" fill="{ACCENT}" fill-opacity="0.14"/>'
            f'<path d="{line}" fill="none" stroke="{ACCENT}" stroke-width="2" stroke-linejoin="round"/>')


def preview():
    nav = ["Home", "Ops", "Nodes", "Services", "Projects", "Tasks", "Activity"]
    counts = {"Nodes": "4", "Projects": "3"}
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="720" viewBox="0 0 1200 720">',
             f'<rect width="1200" height="720" fill="{BG}"/>',
             f'<rect width="200" height="720" fill="{SURFACE}"/><line x1="200" y1="0" x2="200" y2="720" stroke="{LINE}"/>',
             f'<rect x="22" y="22" width="28" height="28" rx="7" fill="{ACCENT}"/>', text(36, 42, "L", 15, "#0b1a29", 700, anchor="middle"),
             text(60, 42, "LabMon", 16, TEXT, 650)]
    for i, item in enumerate(nav):
        y = 92 + i * 38
        if i == 0:
            parts.append(f'<rect x="12" y="{y - 22}" width="176" height="32" rx="7" fill="{SURFACE2}"/>')
        parts.append(text(28, y, item, 14, TEXT if i == 0 else TEXT2, 600 if i == 0 else 400))
        if item in counts:
            parts.append(text(176, y, counts[item], 12, TEXT3, anchor="end"))
    parts += [f'<circle cx="30" cy="690" r="4" fill="{OK}"/>', text(42, 694, "Live · updated just now", 12, TEXT3)]

    parts += [panel(224, 24, 952, 84), f'<circle cx="254" cy="66" r="13" fill="{OK}" fill-opacity="0.18"/>',
              f'<circle cx="254" cy="66" r="7" fill="{OK}"/>', text(282, 61, "Everything is running", 22, TEXT, 680),
              text(282, 86, "4 of 4 nodes online · 23 services running · 3 live projects", 14, TEXT2)]
    cards = [("nas", "Storage and backups", [("CPU", 12), ("Memory", 41), ("Disk", 68)], 6),
             ("homeserver", "Media and home automation", [("CPU", 23), ("Memory", 55), ("Disk", 47)], 9),
             ("gpu-box", "Model training", [("CPU", 71), ("Memory", 64), ("Disk", 38)], 3),
             ("pi", "DNS and monitoring", [("CPU", 8), ("Memory", 33), ("Disk", 22)], 5)]
    for i, card in enumerate(cards):
        parts.append(node_card(224 + i * 242, 128, *card))

    parts += [panel(224, 324, 560, 372), text(248, 358, "homeserver · CPU", 14, TEXT2), text(760, 360, "23.4%", 26, TEXT, 680, anchor="end"),
              text(248, 380, "last 24 hours", 12, TEXT3), chart(248, 420, 512, 250)]
    services = [("Jellyfin", "Running", OK), ("Home Assistant", "Running", OK), ("Website", "Up · 200 · 41 ms", OK),
                ("Pi-hole", "Running", OK), ("Postgres", "Running", OK), ("Nightly backup", "Not running", IDLE)]
    parts += [panel(800, 324, 376, 372), text(824, 358, "Services", 16, TEXT, 650), text(1152, 358, "All services", 13, ACCENT, anchor="end")]
    for i, (name, state, colour) in enumerate(services):
        y = 404 + i * 46
        if i:
            parts.append(f'<line x1="824" y1="{y - 26}" x2="1152" y2="{y - 26}" stroke="{LINE}"/>')
        parts += [f'<circle cx="830" cy="{y - 5}" r="4.5" fill="{colour}"/>', text(846, y, name, 14, TEXT),
                  text(1152, y, state, 13, TEXT2, anchor="end")]
    parts.append("</svg>")
    return "".join(parts) + "\n"


FAVICON = (f'<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 64 64">'
           f'<rect width="64" height="64" rx="15" fill="{ACCENT}"/>'
           f'<path d="M22 16 V46 H44" fill="none" stroke="#0b1a29" stroke-width="7" stroke-linecap="round" stroke-linejoin="round"/>'
           f'<circle cx="44" cy="22" r="5" fill="#0b1a29"/></svg>\n')

Path("site/preview.svg").write_text(preview())
Path("site/favicon.svg").write_text(FAVICON)
print("wrote site/preview.svg and site/favicon.svg")
