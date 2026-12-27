"""The plain-words "Is sports betting skill or luck?" guide on skill.html (12/27).
Checks it is wired in, uses the site's own record files, dates its figures, names the
problem-gambling helpline and never tells anyone to bet. Runs js/skill_guide.js under node."""
import json, os, re, shutil, subprocess
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _read(p):
    with open(os.path.join(ROOT, p), encoding="utf-8") as f:
        return f.read()


def test_page_loads_the_guide():
    h = _read("skill.html")
    assert 'id="guide"' in h and "js/skill_guide.js" in h
    assert h.index('id="guide"') < h.index('id="desks"')


def test_helpline_and_no_advice_in_source():
    js = _read("js/skill_guide.js")
    assert "1-800-MY-RESET" in js and "18006973738" in js and "1-800-697-3738" in js
    assert "ncpgambling.org" in js and "Dec 27, 2026" in js
    assert not re.search(r"\b(you should bet|place a bet|bet now|lock of)\b", js, re.I)


def _node(script):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    r = subprocess.run([node, "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_picks_to_tell_math():
    out = _node("const G=require('./js/skill_guide.js');console.log(JSON.stringify([G.picksToTell(55,52.4),G.picksToTell(52.4,52.4),G.picksToTell(65.5,66.6)]))")
    assert 1400 < out[0] < 1550 and out[1] is None and out[2] > 7000


def test_guide_uses_real_record_and_dates_it():
    out = _node("const G=require('./js/skill_guide.js'),L=require('./data/ledger_summary.json'),S=require('./data/skill_meter.json');"
                "const M=G.model(L,S);console.log(JSON.stringify({m:M,h:G.html(M)}))")
    L = json.loads(_read("data/ledger_summary.json"))
    m, h = out["m"], out["h"]
    assert m["n"] == L["n_settled"] and m["wins"] == L["wins"]
    assert f'{L["n_settled"]:,}' in h and f'{L["wins"]:,}' in h
    assert "ledger updated" in h and "data through" in h
    assert "NBA picks won" in h and "break even" in h
    assert "1-800-MY-RESET" in h
    assert not re.search(r"\b(you should bet|place a bet|bet now)\b", h, re.I)
