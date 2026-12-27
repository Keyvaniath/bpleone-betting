"""Temporary layout probe for wins-losses.html (probe branch only)."""
import json, os, sys
from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8000/"
OUT = "probe-out"
os.makedirs(OUT, exist_ok=True)
results = {}
fail = False
with sync_playwright() as pw:
    br = pw.chromium.launch()
    for name, w, h in (("phone", 390, 844), ("desktop", 1280, 900)):
        ctx = br.new_context(viewport={"width": w, "height": h}, device_scale_factor=2 if name == "phone" else 1)
        # test harness only: mark the site's first-visit age notice as seen so the content is visible
        ctx.add_init_script("try{localStorage.setItem('edgestat_age_verified_v1','yes')}catch(e){}")
        pg = ctx.new_page()
        errs = []
        pg.on("console", lambda m, errs=errs: errs.append("console." + m.type + ": " + m.text) if m.type == "error" else None)
        pg.on("pageerror", lambda e, errs=errs: errs.append("pageerror: " + str(e)))
        pg.on("requestfailed", lambda r, errs=errs: errs.append("requestfailed: " + r.url + " " + str(r.failure)))
        pg.goto(BASE + "wins-losses.html", wait_until="networkidle")
        pg.wait_for_selector("#desks .wl", timeout=15000)
        pg.wait_for_timeout(4800)  # nav.js re-tags scrollable blocks at 1.5 s and 4 s
        # open every cross-tab so their widths are measured too
        pg.evaluate("() => document.querySelectorAll('details').forEach(d => d.open = true)")
        pg.wait_for_timeout(300)
        m = pg.evaluate("""() => {
          const iw = window.innerWidth, de = document.documentElement;
          const wide = [];
          document.querySelectorAll('main *').forEach(el => { const r = el.getBoundingClientRect();
            if (r.width && (r.right > iw + 1 || r.left < -1)) wide.push(el.tagName + '.' + el.className + ' ' + Math.round(r.left) + '..' + Math.round(r.right)); });
          const clipped = [];
          document.querySelectorAll('.wl, .hl li').forEach(c => { const cr = c.getBoundingClientRect();
            c.querySelectorAll('*').forEach(el => { const r = el.getBoundingClientRect();
              if (r.width && (r.right > cr.right + 0.5 || r.left < cr.left - 0.5)) clipped.push((el.innerText || '').slice(0, 40)); }); });
          return {innerWidth: iw, docScrollWidth: de.scrollWidth, bodyScrollWidth: document.body.scrollWidth,
                  rows: document.querySelectorAll('#desks .wl').length, details: document.querySelectorAll('details').length,
                  wide: wide.slice(0, 20), n_wide: wide.length, clipped: clipped.slice(0, 20),
                  note: document.getElementById('pricenote').innerText, sub: document.getElementById('sub').innerText.slice(0, 160),
                  leaks: [...document.querySelectorAll('#leaks li')].map(e => e.innerText.replace(/\\s+/g, ' ')),
                  best: [...document.querySelectorAll('#best li')].map(e => e.innerText.replace(/\\s+/g, ' ')),
                  h2: [...document.querySelectorAll('main h2')].map(e => e.innerText),
                  scrollable: document.querySelectorAll('.is-scrollable').length};
        }""")
        m["errors"] = errs
        m["overflow"] = m["docScrollWidth"] > m["innerWidth"] or m["bodyScrollWidth"] > m["innerWidth"] or m["n_wide"] > 0
        if m["overflow"] or errs or m["clipped"] or m["rows"] == 0:
            fail = True
        pg.evaluate("() => document.querySelectorAll('details').forEach(d => d.open = false)")
        pg.screenshot(path=f"{OUT}/wins-losses-{name}.png", full_page=True)
        pg.screenshot(path=f"{OUT}/wins-losses-{name}-top.png", full_page=False)
        if name == "desktop":
            results["nav_has_link"] = pg.evaluate("() => !!document.querySelector('nav.mainnav a[href=\"wins-losses.html\"]')")
        results[name] = m
        ctx.close()
    ctx = br.new_context(viewport={"width": 390, "height": 844})
    pg = ctx.new_page()
    pg.goto(BASE + "scorecard.html", wait_until="domcontentloaded")
    results["scorecard_link"] = pg.evaluate("() => !!document.querySelector('a[href=\"wins-losses.html\"]')")
    br.close()
if not results.get("scorecard_link"):
    fail = True
json.dump(results, open(f"{OUT}/results.json", "w"), indent=1)
print(json.dumps(results, indent=1))
print("PROBE", "FAIL" if fail else "PASS")
sys.exit(1 if fail else 0)
# run 2: feature eee69ba, desk total line + nowrap figures
