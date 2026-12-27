"""Anonymous visit count: every real page loads it, nothing personal, page views only, the privacy policy says so."""
import os
import re

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")


def read(p):
    return open(os.path.join(ROOT, p), encoding="utf-8", errors="ignore").read()


def test_every_real_page_loads_the_counter():
    nav = read("js/nav.js")
    assert "js/visits.js" in nav
    missing = []
    for f in os.listdir(ROOT):
        if not f.endswith(".html") or f in ("404.html", "widget.html"):
            continue
        h = read(f)
        if re.search(r'name=["\']robots["\'][^>]*noindex', h[:6000], re.I) or 'http-equiv="refresh"' in h[:6000]:
            continue
        if "js/nav.js" not in h:
            missing.append(f)
    assert not missing, missing


def test_counter_sends_nothing_personal():
    v = read("js/visits.js")
    code = re.sub(r"//.*", "", v)
    assert "document.cookie" not in code
    assert not re.search(r"email|userAgent|geolocation", code, re.I)
    assert "'betting:'" in code, "pages kept apart from the options site's"
    assert "bpleone_no_track" in code
    assert "addEventListener('click'" not in code, "page views only"
    assert "event: 'pageview'" in code


def test_privacy_policy_matches():
    p = read("privacy.html")
    assert "load no analytics" not in p and "no analytics script of any kind" not in p
    assert "anonymous visit count" in p and "bpleone_no_track" in p and "No name, email, cookie or IP address" in p
