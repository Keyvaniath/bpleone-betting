"""Temporary layout probe for nba-projections.html and its offline preview (probe branch only)."""
import json, os, sys
from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8000/"
OUT = "probe-out"
os.makedirs(OUT, exist_ok=True)
results, fail = {}, False
MEASURE = """() => {
  const iw = window.innerWidth, de = document.documentElement, wide = [];
  document.querySelectorAll('main *').forEach(el => { const r = el.getBoundingClientRect();
    if (r.width && (r.right > iw + 1 || r.left < -1)) wide.push(el.tagName + '.' + el.className + ' ' + Math.round(r.left) + '..' + Math.round(r.right)); });
  const clipped = [];
  document.querySelectorAll('main table').forEach(t => { if (t.scrollWidth > t.clientWidth + 1) clipped.push('table ' + t.scrollWidth + '>' + t.clientWidth); });
  return {innerWidth: iw, docScrollWidth: de.scrollWidth, bodyScrollWidth: document.body.scrollWidth, n_wide: wide.length, wide: wide.slice(0, 15),
          clipped: clipped, cards: document.querySelectorAll('#slate .card').length,
          verdict: (document.getElementById('verdict') || {}).innerText || '', note: ((document.getElementById('pricenote') || {}).innerText || '').slice(0, 160)};
}"""
with sync_playwright() as pw:
    br = pw.chromium.launch()
    for page, tag in (("probe-in/nba-projections-preview.html", "preview"), ("nba-projections.html", "page")):
        for name, w, h in (("phone", 390, 844), ("desktop", 1280, 900)):
            ctx = br.new_context(viewport={"width": w, "height": h}, device_scale_factor=2 if name == "phone" else 1)
            ctx.add_init_script("try{localStorage.setItem('edgestat_age_verified_v1','yes')}catch(e){}")
            pg = ctx.new_page()
            errs, ext = [], []
            pg.on("console", lambda m, errs=errs: errs.append("console." + m.type + ": " + m.text) if m.type == "error" else None)
            pg.on("pageerror", lambda e, errs=errs: errs.append("pageerror: " + str(e)))
            pg.on("requestfailed", lambda r, errs=errs: errs.append("requestfailed: " + r.url + " " + str(r.failure)))
            pg.on("request", lambda r, ext=ext: ext.append(r.url) if not r.url.startswith(BASE) and not r.url.startswith("data:") else None)
            pg.goto(BASE + page, wait_until="networkidle")
            pg.wait_for_selector("#slate .card", timeout=15000)
            pg.wait_for_timeout(4800 if tag == "page" else 800)
            m = pg.evaluate(MEASURE)
            m["errors"], m["external_requests"] = errs, ext
            m["overflow"] = m["docScrollWidth"] > m["innerWidth"] or m["bodyScrollWidth"] > m["innerWidth"] or m["n_wide"] > 0
            if m["overflow"] or errs or m["clipped"] or (tag == "preview" and ext) or not m["verdict"]:
                fail = True
            pg.screenshot(path=f"{OUT}/{tag}-{name}.png", full_page=True)
            results[f"{tag}-{name}"] = m
            ctx.close()
    ctx = br.new_context(viewport={"width": 1280, "height": 900})
    ctx.add_init_script("try{localStorage.setItem('edgestat_age_verified_v1','yes')}catch(e){}")
    pg = ctx.new_page()
    pg.goto(BASE + "nba-projections.html", wait_until="networkidle")
    pg.wait_for_timeout(2000)
    results["nav_link"] = pg.evaluate("() => !!document.querySelector('a[href=\"nba-projections.html\"]')")
    br.close()
json.dump(results, open(f"{OUT}/results.json", "w"), indent=1)
print(json.dumps(results, indent=1))
print("PROBE", "FAIL" if fail else "PASS")
sys.exit(1 if fail else 0)
# run 2: number wrapping fix + preview header wrap
