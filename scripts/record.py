"""Record the real end-to-end demo with Playwright (frames + timings).

Run with the server on 127.0.0.1:8000:  python scripts/record.py
Writes frames to scripts/out/frames and timings to scripts/out/run.json
"""
import json
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8000"
OUT = Path(__file__).resolve().parent / "out"
FR = OUT / "frames"
FR.mkdir(parents=True, exist_ok=True)
for f in FR.glob("*.png"):
    f.unlink()
frames = []  # (file, kind, caption, seconds, tap)


def shot(page, name, kind, caption, secs, tap=None):
    path = FR / f"{len(frames):02d}-{name}.png"
    page.screenshot(path=str(path))
    frames.append({"file": path.name, "kind": kind, "caption": caption, "secs": secs, "tap": tap})


def box(loc):
    b = loc.bounding_box()
    return [b["x"] + b["width"] / 2, b["y"] + b["height"] / 2]


import urllib.request
urllib.request.urlopen(urllib.request.Request(BASE + "/api/reset", method="POST"))

with sync_playwright() as p:
    br = p.chromium.launch()
    phone = br.new_context(viewport={"width": 400, "height": 640}, device_scale_factor=2,
                           is_mobile=True, has_touch=True)
    desk = br.new_context(viewport={"width": 560, "height": 1000}, device_scale_factor=2)
    crew = phone.new_page()
    dash = desk.new_page()
    dash.goto(BASE + "/")
    dash.wait_for_selector('[data-testid="co-2"]')

    # 1. crew writes the change order on site
    crew.goto(BASE + "/new")
    crew.wait_for_timeout(400)
    crew.get_by_test_id("title").fill("Add 2 pendant")
    shot(crew, "type1", "phone", "On site: the homeowner asks for a change", 1.3)
    crew.get_by_test_id("title").fill("Add 2 pendant lights over island")
    crew.get_by_test_id("reason").fill("Homeowner request during rough-in")
    crew.get_by_test_id("label-0").fill("Pendant light, supplied + fitted")
    crew.get_by_test_id("qty-0").fill("2")
    crew.get_by_test_id("price-0").fill("185")
    crew.get_by_test_id("add-line").click()
    crew.get_by_test_id("label-1").fill("Electrician (hours)")
    crew.get_by_test_id("qty-1").fill("3")
    crew.get_by_test_id("price-1").fill("90")
    crew.get_by_test_id("days").fill("1")
    crew.get_by_test_id("days").dispatch_event("input")
    crew.evaluate("calc()")
    crew.get_by_test_id("send").scroll_into_view_if_needed()
    tap = box(crew.get_by_test_id("send"))
    shot(crew, "filled", "phone", "Crew writes it: price + days added", 2.4, tap)
    with crew.expect_response("**/api/jobs/1/change-orders") as resp:
        t_send = time.perf_counter()
        crew.get_by_test_id("send").click()
    info = resp.value.json()
    crew.wait_for_selector("#sent", state="visible")
    shot(crew, "sent", "phone", "Texted to the homeowner, no app needed", 1.8)

    # 2. office dashboard: on hold
    dash.wait_for_selector('[data-testid="co-3"]')
    shot(dash, "dash-hold", "desk", "Office: on hold until it is signed", 2.2)

    # 3. homeowner opens the link
    home = phone.new_page()
    home.goto(info["link"].replace("http://127.0.0.1:8000", BASE))
    home.wait_for_selector('[data-testid="co-title"]')
    home.wait_for_timeout(300)
    shot(home, "home-view", "phone", "Homeowner sees what changes and the cost", 2.4)
    home.evaluate("window.scrollTo(0, 250)")
    home.wait_for_timeout(200)
    shot(home, "home-total", "phone", "...and the new total + finish date", 2.0)

    # 4. sign
    home.get_by_test_id("name").scroll_into_view_if_needed()
    home.get_by_test_id("name").fill("Jordan Ellis")
    pad = home.get_by_test_id("pad")
    pad.scroll_into_view_if_needed()
    b = pad.bounding_box()
    x0, y0 = b["x"] + 40, b["y"] + b["height"] * 0.62
    import math
    pts = []
    for i in range(0, 61):
        t = i / 60
        # cursive-looking loops: forward drift plus loops
        pts.append((t * 235 + 20 * math.sin(t * 24), -42 * abs(math.sin(t * 9)) * (1 - 0.35 * t) + 12 * math.cos(t * 24)))
    home.mouse.move(x0, y0)
    home.mouse.down()
    for dx, dy in pts[: len(pts) // 2]:
        home.mouse.move(x0 + dx, y0 + dy, steps=2)
    shot(home, "sign1", "phone", "Signs with a finger, no login", 0.9)
    for dx, dy in pts[len(pts) // 2:]:
        home.mouse.move(x0 + dx, y0 + dy, steps=2)
    home.mouse.up()
    home.get_by_test_id("consent").check()
    home.get_by_test_id("approve").scroll_into_view_if_needed()
    tap = box(home.get_by_test_id("approve"))
    shot(home, "sign2", "phone", "Signs with a finger, no login", 1.6, tap)
    with home.expect_response("**/approve") as ar:
        t_approve = time.perf_counter()
        home.get_by_test_id("approve").click()
    appr = ar.value.json()
    home.wait_for_selector("#done", state="visible")
    shot(home, "signed", "phone", "Signed version locked (SHA-256)", 1.9)

    # 5. dashboard updates by itself (it polls every 1 s)
    dash.wait_for_function("document.querySelector('[data-testid=status-3]').textContent==='Signed'")
    t_dash = time.perf_counter()
    dash_s = round(t_dash - t_approve, 2)
    dash.wait_for_timeout(150)
    shot(dash, "dash-signed", "desk", f"Office dashboard updated in {dash_s} s (demo run)", 2.8)

    # 6. final invoice from signed change orders only
    dash.goto(BASE + "/invoice")
    dash.wait_for_selector('[data-testid="inv-total"]:not(:empty)')
    shot(dash, "invoice", "desk", "Final invoice: only signed changes", 2.6)
    br.close()

run = {"frames": frames, "approve_processing_ms": appr["processing_ms"],
       "create_processing_ms": info["processing_ms"], "dashboard_after_approve_s": dash_s,
       "record_hash": appr["record_hash"], "signed_at": appr["signed_at"]}
(OUT / "run.json").write_text(json.dumps(run, indent=2))
print(json.dumps({k: v for k, v in run.items() if k != "frames"}, indent=2))
