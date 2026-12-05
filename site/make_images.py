"""Write site/favicon.svg (run on ms1 in the LabMon repo).

Presentation attributes only (no style attributes or <style>), so the icon
passes a strict Content-Security-Policy. The page's screenshots, site/screenshot.jpg
and site/breakdown.jpg, are taken from `labmon demo` (made-up nodes) by
guide/scripts/screenshots.mjs (site-home, site-breakdown).
"""
from pathlib import Path

ACCENT = "#6cb6ff"

FAVICON = (f'<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 64 64">'
           f'<rect width="64" height="64" rx="15" fill="{ACCENT}"/>'
           f'<path d="M22 16 V46 H44" fill="none" stroke="#0b1a29" stroke-width="7" stroke-linecap="round" stroke-linejoin="round"/>'
           f'<circle cx="44" cy="22" r="5" fill="#0b1a29"/></svg>\n')

Path("site/favicon.svg").write_text(FAVICON)
print("wrote site/favicon.svg")
