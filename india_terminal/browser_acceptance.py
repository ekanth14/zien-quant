"""Exercise the seven dashboard pages with local archive data and a disposable account.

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
                expect(page.get_by_text("Sign in to view your paper account")).to_be_visible()
                page.locator("#account").click()
                page.locator("#password").fill(password)
                page.locator("#authform .primary").click()
                expect(page.locator("#botForm")).to_be_visible()
                for path,selector in [("/","#chart"),("/markets","#listing tbody"),
                        ("/scanner","#listing tbody"),("/lab","#content tbody"),("/bots","#botForm"),
                        ("/system","#runMode"),("/pnl","#content .tiles")]:
                    page.locator(f'nav a[href="{path}"]').click()
                    print(f"Checking {width}px {path}",flush=True)
                    page.wait_for_function("s => document.querySelector(s) || document.querySelector('#retry')",arg=selector,timeout=240000)
                    assert not page.locator("#retry").count(), (path,page.locator("#content").inner_text())
                    expect(page.locator(selector).first).to_be_visible()
                    dimensions = page.evaluate("[innerWidth,document.documentElement.scrollWidth]")
                    assert dimensions == [width,width], (path,width,dimensions)
                    if path=="/markets":
                        page.locator("#search").fill("BPCL")
                        expect(page.locator("#listing").get_by_role("link",name="BPCL",exact=True)).to_be_visible()
                    if path=="/lab":
                        page.get_by_role("link",name="Portfolio replay").click()
                        expect(page.get_by_role("heading",name="Portfolio value")).to_be_visible(timeout=18000)
                        assert page.evaluate("[innerWidth,document.documentElement.scrollWidth]")==[width,width]
                        page.locator('[name="model"]').select_option("lowvol")
                        page.get_by_role("button",name="Run replay").click()
                        expect(page.get_by_role("heading",name="Low volatility with trend filter")).to_be_visible(timeout=15000)
                    if path=="/bots" and width==375:
                        page.get_by_role("button",name="Create bot").click()
                        expect(page.get_by_role("link",name="NIFTYBEES")).to_be_visible()
                    if path=="/pnl":
                        expect(page.get_by_role("heading",name="Recent fills")).to_be_visible()
                        page.locator("#units").click()
                page.locator("#account").click()
                expect(page.get_by_text("Sign in to view your paper account")).to_be_visible()
                assert not errors, errors
                print(f"{width}px: seven pages, page widths, sign-in and sign-out passed",flush=True)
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
