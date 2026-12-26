"""Temporary layout probe for the real-prices preview (probe/real-prices branch only)."""
import json
import os
from playwright.sync_api import sync_playwright

OUT = "probe-out"
os.makedirs(OUT, exist_ok=True)
URL = "http://127.0.0.1:8000/tools/probe/real-prices-preview.html"
res = {}
with sync_playwright() as p:
    b = p.chromium.launch()
    for name, w, h in (("phone", 390, 844), ("desktop", 1280, 900)):
        pg = b.new_page(viewport={"width": w, "height": h}, device_scale_factor=2 if name == "phone" else 1)
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        reqs = []
        pg.on("request", lambda r: reqs.append(r.url))
        pg.goto(URL, wait_until="networkidle")
        pg.wait_for_timeout(500)
        m = pg.evaluate("""() => ({sw: document.documentElement.scrollWidth, iw: innerWidth,
            cards: document.querySelectorAll('.rp-card').length,
            priced: document.querySelectorAll('.rp-card.priced').length,
            covRows: document.querySelectorAll('.rp-cov tbody tr').length,
            firstBadge: (document.querySelector('.rp-badge.book')||{}).textContent || null,
            h: document.documentElement.scrollHeight})""")
        m["errors"] = errs
        m["external_requests"] = [u for u in reqs if not u.startswith("http://127.0.0.1:8000/")]
        pg.screenshot(path=f"{OUT}/real-prices-{name}.png", full_page=True)
        pg.screenshot(path=f"{OUT}/real-prices-{name}-top.png")
        res[name] = m
    b.close()
json.dump(res, open(f"{OUT}/results.json", "w"), indent=1)
print(json.dumps(res, indent=1))
ok = all(r["sw"] <= r["iw"] and not r["errors"] and not r["external_requests"] and r["cards"] > 0 for r in res.values())
raise SystemExit(0 if ok else 1)
