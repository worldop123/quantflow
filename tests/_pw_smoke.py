"""Playwright launch smoke test: verify chromium can start within 30s."""
import sys, time
print("[smoke] importing playwright...", flush=True)
from playwright.sync_api import sync_playwright
print("[smoke] starting playwright context...", flush=True)
t0 = time.time()
with sync_playwright() as p:
    print(f"[smoke] launching chromium (elapsed {time.time()-t0:.1f}s)...", flush=True)
    browser = p.chromium.launch(headless=True)
    print(f"[smoke] chromium launched in {time.time()-t0:.1f}s ✓", flush=True)
    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto("http://127.0.0.1:3000/", timeout=20000)
    title = page.title()
    print(f"[smoke] frontend title: '{title}' (elapsed {time.time()-t0:.1f}s)", flush=True)
    ctx.close()
    browser.close()
print(f"[smoke] DONE in {time.time()-t0:.1f}s ✓✓", flush=True)
