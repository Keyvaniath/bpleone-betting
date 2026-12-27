"""Link-preview cards: dated record from the ledger, losses shown, no edge claim, every main page points at its card."""
import os
import re
import struct

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
PAGES = ["index", "track-record", "picks", "tonight", "tonight-minute", "nfl", "skill", "nba-projections"]


def _size(path):
    with open(path, "rb") as f:
        head = f.read(24)
    return struct.unpack(">II", head[16:24])


def test_every_main_page_points_at_its_own_card():
    for p in PAGES:
        html = open(os.path.join(ROOT, p + ".html"), encoding="utf-8").read()
        url = "https://betting.bpleone.com/assets/share/%s.png" % p
        assert '<meta property="og:image" content="%s">' % url in html, p
        assert '<meta name="twitter:image" content="%s">' % url in html, p
        assert os.path.exists(os.path.join(ROOT, "assets", "share", p + ".png")), p


def test_cards_are_1200_by_630():
    for p in PAGES:
        assert _size(os.path.join(ROOT, "assets", "share", p + ".png")) == (1200, 630), p
    assert _size(os.path.join(ROOT, "assets", "og-card.png")) == (1200, 630)


def test_card_text_is_honest():
    src = open(os.path.join(ROOT, "python", "share_cards.py"), encoding="utf-8").read()
    text = " ".join(re.findall(r'"([^"]{12,})"', src))
    assert not re.search(r"beat the (book|market)|winning|profitable|guarantee|lock of|one pick a day", text, re.I)
    assert "losses included" in text or "keeps every loss" in text
    assert "as of" in src and "net_units" in src and "ledger_summary.json" in src
    assert "no proven edge" in text


def test_no_stock_line_left():
    for name in os.listdir(ROOT):
        if name.endswith(".html"):
            assert "quantitative sports-betting analytics: model edges" not in open(os.path.join(ROOT, name), encoding="utf-8", errors="ignore").read(), name
