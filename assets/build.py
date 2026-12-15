#!/usr/bin/env python3
"""Regenerate the README art: assets/logo.svg, assets/demo.svg and assets/social.svg.

    python3 assets/build.py

Standard library only. The demo is a transcript of real `lanes.py` output with a
CSS timeline; a reduced-motion reader sees the whole transcript at once.
"""

from __future__ import annotations

import html
from pathlib import Path

HERE = Path(__file__).resolve().parent

BG = "#0d1117"
EDGE = "#30363d"
INK = "#e6edf3"
DIM = "#8b949e"
TEXT = "#c9d1d9"
AMBER = "#f0a35e"
TEAL = "#4fd1b5"
GREEN = "#3fb950"
RED = "#f85149"
MONO = "ui-monospace, 'DejaVu Sans Mono', Menlo, Consolas, monospace"


def mark(x: float = 0, y: float = 0, scale: float = 1.0, badge: bool = True) -> str:
    """The mark: three lanes (two engines and the main thread) merge into one trunk that ends in a check."""
    body = f"""
  <g fill="none" stroke-linecap="round" stroke-linejoin="round" stroke-width="14">
    <path d="M40 64 H92 C142 64 142 128 192 128" stroke="{AMBER}"/>
    <path d="M40 192 H92 C142 192 142 128 192 128" stroke="{INK}" stroke-opacity="0.78"/>
    <path d="M40 128 H196" stroke="{TEAL}"/>
    <path d="M176 128 H198" stroke="{INK}"/>
  </g>
  <circle cx="40" cy="64" r="8" fill="{AMBER}"/>
  <circle cx="40" cy="128" r="8" fill="{TEAL}"/>
  <circle cx="40" cy="192" r="8" fill="{INK}" fill-opacity="0.78"/>
  <circle cx="216" cy="128" r="22" fill="{INK}"/>
  <path d="M205 128.5 l8 8 l14 -16" fill="none" stroke="{BG}" stroke-width="7" stroke-linecap="round" stroke-linejoin="round"/>"""
    back = (
        f'\n  <rect x="4" y="4" width="248" height="248" rx="56" fill="{BG}" stroke="{EDGE}" stroke-width="2"/>'
        if badge
        else ""
    )
    return f'<g transform="translate({x} {y}) scale({scale})">{back}{body}\n</g>'


def logo() -> str:
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256" width="256" height="256" role="img" aria-labelledby="t">
  <title id="t">meta-harness: three lanes merge into one verified trunk</title>
{mark()}
</svg>
"""


# (kind, text). kinds: cmd, out, bad, good
TRANSCRIPT = [
    ("cmd", "lanes.py add api --engine claude --own 'src/api/**'"),
    ("cmd", "lanes.py add worker --engine codex --own 'src/worker/**'"),
    ("cmd", "lanes.py check"),
    ("good", "ok: 2 lanes, no overlapping paths, no shared claims"),
    ("cmd", "lanes.py run-codex worker --brief worker.md"),
    ("out", "lane worker: reported"),
    ("cmd", "lanes.py audit worker"),
    ("bad", "protected path touched: package-lock.json"),
    ("cmd", "lanes.py set worker --state integrated"),
    ("bad", "lanes: lane 'worker' has no passing audit; run `lanes.py audit worker` first"),
    ("cmd", "lanes.py audit worker"),
    ("good", "audit ok: 4 files"),
    ("cmd", "lanes.py set worker --state integrated"),
    ("good", "lane worker: integrated"),
]
COLORS = {"cmd": TEXT, "out": DIM, "bad": RED, "good": GREEN}
STEP = 0.8  # seconds between transcript lines
HOLD = 4.0  # seconds the full transcript stays up before the loop restarts


def demo() -> str:
    width, left, top, pitch = 880, 30, 116, 24
    height = top + pitch * len(TRANSCRIPT) + 62
    total = STEP * len(TRANSCRIPT) + HOLD
    rules, rows = [], []
    for i, (kind, text) in enumerate(TRANSCRIPT):
        start = 100 * (0.6 + STEP * i) / total
        rules.append(
            f"@keyframes s{i}{{0%,{start:.2f}%{{opacity:0}}{start + 0.4:.2f}%,96%{{opacity:1}}99%,100%{{opacity:0}}}}"
            f".r{i}{{animation:s{i} {total:.1f}s linear infinite}}"
        )
        y = top + pitch * i
        prompt = f'<tspan fill="{GREEN}">&#10095; </tspan>' if kind == "cmd" else '<tspan fill="none">&#10095; </tspan>'
        weight = ' font-weight="bold"' if kind in ("good", "bad") else ""
        rows.append(
            f'  <text class="ln r{i}" x="{left}" y="{y}" xml:space="preserve" fill="{COLORS[kind]}"{weight}>'
            f"{prompt}{html.escape(text, quote=False)}</text>"
        )
    caption_y = top + pitch * len(TRANSCRIPT) + 30
    style = (
        ".ln{opacity:0}" + "".join(rules)
        + "@media (prefers-reduced-motion: reduce){.ln{animation:none;opacity:1}}"
    )
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" role="img" aria-label="A terminal session: two lanes are planned and checked, a Codex lane reports, its audit fails on a protected file, the integration is refused, then the audit passes and the lane is integrated.">
  <style>
    text{{font-family:{MONO};font-size:14.5px}}
    {style}
  </style>
  <rect x="8" y="8" width="{width - 16}" height="{height - 16}" rx="12" fill="{BG}" stroke="{EDGE}" stroke-width="1.5"/>
  <circle cx="34" cy="34" r="6.5" fill="#ff5f56"/>
  <circle cx="56" cy="34" r="6.5" fill="#ffbd2e"/>
  <circle cx="78" cy="34" r="6.5" fill="#27c93f"/>
  <text x="{width / 2}" y="39" text-anchor="middle" fill="{DIM}" font-size="13">meta-harness</text>
  <line x1="8" y1="56" x2="{width - 8}" y2="56" stroke="#21262d"/>
  <text x="{left}" y="82" fill="{DIM}" font-size="13">one main thread, many lanes. the audit decides, not the lane's report.</text>
{chr(10).join(rows)}
  <line x1="{left}" y1="{caption_y - 20}" x2="{width - left}" y2="{caption_y - 20}" stroke="#21262d"/>
  <text x="{left}" y="{caption_y + 2}" fill="{DIM}" font-size="12.5">claude subagents and codex runs share one ledger. lanes cannot overlap or stray.</text>
</svg>
"""


def social() -> str:
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 640" width="1280" height="640" role="img" aria-label="meta-harness">
  <rect width="1280" height="640" fill="{BG}"/>
  <rect x="24" y="24" width="1232" height="592" rx="28" fill="none" stroke="{EDGE}" stroke-width="2"/>
  {mark(110, 228, 1.17, badge=False)}
  <text x="470" y="318" font-family="{MONO}" font-size="84" font-weight="bold" fill="{INK}">meta-harness</text>
  <text x="474" y="378" font-family="{MONO}" font-size="30" fill="{DIM}">run Claude Code subagents and Codex</text>
  <text x="474" y="418" font-family="{MONO}" font-size="30" fill="{DIM}">side by side without collisions.</text>
  <text x="474" y="498" font-family="{MONO}" font-size="24" fill="{AMBER}">lanes · ledger · audit · integrate</text>
</svg>
"""


def main() -> None:
    (HERE / "logo.svg").write_text(logo())
    (HERE / "demo.svg").write_text(demo())
    (HERE / "social.svg").write_text(social())
    print("wrote logo.svg demo.svg social.svg")


if __name__ == "__main__":
    main()
