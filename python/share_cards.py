"""
EdgeStat -- link-preview cards (what a shared link shows in a text or a post).

Draws a 1200x630 card for each main page from the site's own graded record (data/ledger_summary.json and
data/skill_meter.json), in the site's dark look. Every card shows the real, dated record, losses included,
and none claims an edge. Redrawn at most once per Eastern day (the date is on the card), and saved as small
palette PNGs, so the repo grows by roughly 150 KB a day at most.

Writes assets/share/<page>.png and assets/og-card.png (the card every other page uses).
Run: python share_cards.py [--force]
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys

from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
DATA = os.path.join(ROOT, "data")
OUT = os.path.join(ROOT, "assets")
FONTS = os.path.join(ROOT, "assets", "fonts")
STAMP = os.path.join(OUT, "share", ".drawn-for")
W, H = 1200, 630
BG, PANEL, LINE = (12, 17, 24), (18, 24, 35), (31, 42, 58)
INK, MUTED, GOLD = (231, 237, 246), (159, 176, 200), (217, 164, 65)
GREEN, RED = (74, 222, 128), (248, 113, 113)
MAIN = ["NFL", "NBA", "NHL", "MLB"]


def font(weight: str, size: int):
    return ImageFont.truetype(os.path.join(FONTS, "Inter-%s.otf" % weight), size)


def load(name):
    try:
        with open(os.path.join(DATA, name)) as f:
            return json.load(f)
    except Exception:
        return None


def et_day(iso: str | None) -> dt.date:
    """generated_at is UTC; the card is dated by the Eastern calendar day."""
    try:
        t = dt.datetime.fromisoformat(iso.replace("Z", "")).replace(tzinfo=dt.timezone.utc)
    except Exception:
        t = dt.datetime.now(dt.timezone.utc)
    off = -4 if 3 <= t.month <= 10 else -5  # close enough for a date stamp
    return (t + dt.timedelta(hours=off)).date()


def units(x: float) -> str:
    return ("+" if x >= 0 else "\u2212") + "{:,.1f}".format(abs(x)) + " units"


def wrap(d, text, f, width):
    words, lines, cur = text.split(), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if d.textlength(t, font=f) <= width or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def logo(d, x, y, s):
    d.polygon([(x + s / 2, y), (x, y + s * 0.9), (x + s, y + s * 0.9)], outline=GOLD, width=4)
    d.polygon([(x + s * 0.27, y + s * 0.55), (x + s * 0.73, y + s * 0.55), (x + s / 2, y + s * 0.85)], outline=GOLD, width=3)


def base(title, sub, as_of):
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    logo(d, 64, 46, 44)
    d.text((124, 72), "EdgeStat", font=font("ExtraBold", 30), fill=INK, anchor="lm")
    y = 128
    tf = font("ExtraBold", 56)
    for ln in wrap(d, title, tf, 1070)[:2]:
        d.text((64, y), ln, font=tf, fill=INK)
        y += 68
    y += 8
    sf = font("Regular", 27)
    for ln in wrap(d, sub, sf, 1060)[:2]:
        d.text((64, y), ln, font=sf, fill=MUTED)
        y += 38
    d.text((64, H - 40), "betting.bpleone.com", font=font("SemiBold", 22), fill=GOLD, anchor="lm")
    d.text((W - 64, H - 40), "Record " + as_of + " \u00b7 analysis only, not betting advice \u00b7 21+", font=font("Regular", 20), fill=MUTED, anchor="rm")
    return im, d, y


def total_strip(d, s, top, label):
    d.rounded_rectangle((64, top, W - 64, top + 128), 16, fill=PANEL, outline=LINE, width=2)
    d.text((96, top + 30), label, font=font("SemiBold", 22), fill=MUTED, anchor="lm")
    parts = [("{:,} graded".format(s["settled"]), INK), ("{:,}\u2013{:,}".format(s["wins"], s["losses"]), INK),
             (units(s["net_units"]), GREEN if s["net_units"] >= 0 else RED)]
    size = 44
    while size > 26:
        big = font("ExtraBold", size)
        if sum(d.textlength(t, font=big) for t, _ in parts) + 50 * (len(parts) - 1) <= W - 192:
            break
        size -= 2
    x = 96
    for i, (t, c) in enumerate(parts):
        if i:
            d.text((x + 25, top + 84), "\u00b7", font=big, fill=MUTED, anchor="mm")
            x += 50
        d.text((x, top + 84), t, font=big, fill=c, anchor="lm")
        x += d.textlength(t, font=big)
    return top + 128


def sport_table(d, by, top, rows, total=None):
    h = 46 * (len(rows) + (1 if total else 0)) + 66
    d.rounded_rectangle((64, top, W - 64, top + h), 16, fill=PANEL, outline=LINE, width=2)
    hf, f, fb = font("SemiBold", 20), font("Regular", 28), font("ExtraBold", 28)
    y = top + 30
    for x, t, a in ((96, "Sport", "lm"), (560, "Won\u2013lost", "rm"), (760, "Picks", "rm"), (W - 96, "1 unit a pick", "rm")):
        d.text((x, y), t, font=hf, fill=MUTED, anchor=a)
    y += 44
    items = [(k, by[k]) for k in rows if k in by] + ([("All sports", total)] if total else [])
    for k, s in items:
        bold = k == "All sports"
        d.text((96, y), k, font=fb, fill=INK, anchor="lm")
        d.text((560, y), "{:,}\u2013{:,}".format(s["wins"], s["losses"]), font=fb if bold else f, fill=INK, anchor="rm")
        d.text((760, y), "{:,}".format(s["settled"]), font=fb if bold else f, fill=INK, anchor="rm")
        d.text((W - 96, y), units(s["net_units"]), font=fb, fill=GREEN if s["net_units"] >= 0 else RED, anchor="rm")
        y += 46
    return top + h


def chips(d, items, top):
    x, cf = 64, font("SemiBold", 24)
    for c in items:
        w = d.textlength(c, font=cf) + 44
        d.rounded_rectangle((x, top, x + w, top + 54), 27, fill=PANEL, outline=LINE, width=2)
        d.text((x + w / 2, top + 27), c, font=cf, fill=INK, anchor="mm")
        x += w + 14


def build(force=False):
    led, sk = load("ledger_summary.json"), load("skill_meter.json")
    if not led or "by_sport" not in led:
        print("share_cards: no ledger summary, nothing drawn")
        return []
    day = et_day(led.get("generated_at"))
    as_of = "as of " + day.strftime("%b %-d, %Y")
    try:
        if not force and open(STAMP).read().strip() == day.isoformat():
            print("share_cards: already drawn for", day)
            return []
    except Exception:
        pass
    by = led["by_sport"]
    tot = {"settled": led["n_settled"], "wins": led["wins"], "losses": led["losses"], "net_units": led["net_units"]}
    cards = {}

    im, d, y = base("Sports odds analysis with every pick graded", "NFL, NBA and NHL games at DraftKings prices, the side the models take, and a public record that keeps every loss.", as_of)
    total_strip(d, tot, y + 24, "All graded picks, all sports, 1 unit a pick")
    cards["default"] = cards["index"] = im

    im, d, y = base("Every graded pick, losses included", "Won, lost and units for each sport at the prices recorded.", as_of)
    sport_table(d, by, y + 20, MAIN, tot)
    cards["track-record"] = im

    im, d, y = base("Today's open picks, at the price they were logged", "Each one is graded on the final score and stays in the record.", as_of)
    total_strip(d, tot, y + 24, "All graded picks so far, 1 unit a pick")
    cards["picks"] = im

    im, d, y = base("Tonight's games: prices, grades and line moves", "Every game still to start, with its DraftKings price, the model's grade and the move since the open.", as_of)
    sport_table(d, by, y + 20, ["NFL", "NBA", "NHL"])
    cards["tonight"] = im

    im, d, y = base("Tonight in a minute", "One card per NHL, NBA and NFL game today. A paper test with no proven edge.", as_of)
    sport_table(d, by, y + 20, ["NFL", "NBA", "NHL"])
    cards["tonight-minute"] = im

    if "NFL" in by:
        im, d, y = base("NFL desk: every pick graded", "This week's games at DraftKings prices, the side the model takes, and the desk's full record.", as_of)
        total_strip(d, by["NFL"], y + 24, "NFL graded picks, 1 unit a pick")
        cards["nfl"] = im

    desks = {x.get("sport"): x for x in (sk or {}).get("desks", [])}
    im, d, y = base("Skill or luck?", "Each desk's record against what fair prices would give by luck alone.", as_of)
    top = y + 20
    d.rounded_rectangle((64, top, W - 64, top + 66 + 46 * 2), 16, fill=PANEL, outline=LINE, width=2)
    hf, f, fb = font("SemiBold", 20), font("Regular", 28), font("ExtraBold", 28)
    for x, t, a in ((96, "Desk", "lm"), (470, "Won", "rm"), (740, "Needed to break even", "rm"), (W - 96, "Verdict", "rm")):
        d.text((x, top + 30), t, font=hf, fill=MUTED, anchor=a)
    yy = top + 74
    for k in ("NHL", "NBA"):
        o = (desks.get(k) or {}).get("overall") or {}
        if not o:
            continue
        v = (o.get("verdict") or {}).get("code", "")
        d.text((96, yy), k + " desk", font=fb, fill=INK, anchor="lm")
        d.text((470, yy), "%.1f%%" % o.get("hit_pct", 0), font=f, fill=INK, anchor="rm")
        d.text((740, yy), "%.1f%%" % o.get("breakeven_hit_pct", 0), font=f, fill=INK, anchor="rm")
        d.text((W - 96, yy), {"cant_tell": "Can't tell yet"}.get(v, v.replace("_", " ").capitalize() or "Not tested"), font=fb, fill=GOLD, anchor="rm")
        yy += 46
    cards["skill"] = im

    im, d, y = base("NBA team points, tested against past games", "Each team's projected points for the next slate, and how far the projection and DraftKings' close missed. A study: no picks.", as_of)
    chips(d, ["Next slate", "Average miss in points", "Study only"], y + 30)
    cards["nba-projections"] = im

    os.makedirs(os.path.join(OUT, "share"), exist_ok=True)
    for key, im in cards.items():
        p = os.path.join(OUT, "og-card.png") if key == "default" else os.path.join(OUT, "share", key + ".png")
        im.quantize(colors=64, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE).save(p, optimize=True)
    with open(STAMP, "w") as f:
        f.write(day.isoformat() + "\n")
    print("share_cards:", ", ".join(sorted(cards)), as_of)
    return sorted(cards)


if __name__ == "__main__":
    build(force="--force" in sys.argv)
