"""Exercise the nine dashboard pages with local archive data and a disposable account.

Run from the project root using a Python with Playwright and a local Edge installation.
Set INDIA_TERMINAL_PYTHON to override the dashboard interpreter.
"""
from pathlib import Path
import os
import secrets
import subprocess
import sys
import tempfile
import threading


def serve_fixture():
    from . import service
    from .__main__ import make_server
    from .ledger import Ledger
    from .passwords import hash_password
    with tempfile.TemporaryDirectory() as directory:
        # Read-only reference data the pages list stocks from (universe, NSE reports, controls) is copied in; the
        # account, ledger, positions, bots and watchlist stay disposable.
        for name in ("universe.json", "exchange.json", "controls.json"):
            source = service.STATE / name
            if source.exists():
                (Path(directory) / name).write_bytes(source.read_bytes())
        service.STATE = Path(directory)
        ledger = Ledger(service.STATE / "account.db")
        with ledger.tx() as db:
            db.execute("INSERT INTO admins VALUES(1,?)",(hash_password(sys.stdin.readline().strip()),))
        with make_server(0,ledger) as server:
            print(server.server_port,flush=True)
            def on_exit():
                sys.stdin.read()
                server.shutdown()
            threading.Thread(target=on_exit,daemon=True).start()
            server.serve_forever()


def verify():
    from playwright.sync_api import sync_playwright, expect
    root = Path(__file__).resolve().parents[1]
    python = os.getenv("INDIA_TERMINAL_PYTHON",str(root/"work/india-venv/Scripts/python.exe"))
    password = secrets.token_urlsafe(24)
    server = subprocess.Popen([python,"-m","india_terminal.browser_acceptance","--serve"],
                              cwd=root,stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
    try:
        server.stdin.write(password+"\n")
        server.stdin.flush()
        base = f"http://127.0.0.1:{int(server.stdout.readline())}"
        def drain():
            for _ in server.stdout:
                pass
        threading.Thread(target=drain,daemon=True).start()
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge",headless=True)
            for width in (375,1920):
                context = browser.new_context(viewport={"width":width,"height":900})
                page = context.new_page()
                errors = []
                page.on("pageerror",lambda exc: errors.append(str(exc)))
                page.goto(base+"/bots")
                expect(page.get_by_text("Sign in to see your paper bots")).to_be_visible()
                page.locator("#signin").click()
                page.locator("#li-pass").fill(password)
                page.locator("#f-login .primary").click()
                expect(page.locator("#f-bot")).to_be_visible()
                # ZILLERS India pages: each one's main content selector
                for path,selector in [("/","#price canvas"),("/live",".ltile"),("/markets","#wrap tbody tr"),
                        ("/scanner","#rows tbody tr"),("/quant","#bp-cards .card"),("/lab","#table tbody tr, #table p"),("/bots","#f-bot"),
                        ("/system","#mode"),("/pnl","#tiles div")]:
                    page.locator(f'nav a[href="{path}"]').click()
                    print(f"Checking {width}px {path}",flush=True)
                    page.wait_for_selector(selector,timeout=240000)
                    expect(page.locator(selector).first).to_be_visible()
                    dimensions = page.evaluate("[innerWidth,document.documentElement.scrollWidth]")
                    assert dimensions == [width,width], (path,width,dimensions)
                    if path=="/markets":
                        page.locator("#search").fill("BPCL")
                        expect(page.locator("#wrap").get_by_role("link",name="BPCL",exact=True)).to_be_visible()
                    if path=="/lab":
                        page.locator("#r-model").select_option("lowvol")
                        page.locator("#r-run").click()
                        expect(page.locator("#replay svg")).to_be_visible(timeout=18000)
                        assert page.evaluate("[innerWidth,document.documentElement.scrollWidth]")==[width,width]
                    if path=="/bots" and width==375:
                        page.get_by_role("button",name="CREATE BOT").click()
                        expect(page.get_by_role("link",name="NIFTYBEES")).to_be_visible()
                    if path=="/pnl":
                        expect(page.locator("#fills")).to_be_visible()
                        page.locator('[data-u="full"]').click()
                page.locator("#signin").click()
                page.goto(base+"/pnl")
                expect(page.get_by_text("Sign in to view your paper account")).to_be_visible()
                assert not errors, errors
                print(f"{width}px: nine pages, page widths, sign-in and sign-out passed",flush=True)
                context.close()
            browser.close()
    finally:
        server.stdin.close()
        try:
            server.wait(timeout=15)
        except subprocess.TimeoutExpired:
            server.terminate()
            server.wait()
        server.stdout.close()


if __name__=="__main__":
    serve_fixture() if sys.argv[1:]==["--serve"] else verify()
