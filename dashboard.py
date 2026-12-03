"""Password-protected web dashboard of the AUX energy report, refreshed from the AUX cloud on a timer (Render web service)."""
from __future__ import annotations

import base64
import hmac
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

import send_energy_email as mail

ROOT = Path(__file__).resolve().parent
BANNER = "<!--dashboard-banner-->"
MIN_MANUAL_GAP = 300  # seconds between "refresh now" requests, so the cloud account is not hammered
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Robots-Tag": "noindex, nofollow",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; img-src data:; style-src 'unsafe-inline'; "
                               "form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
}


def data_uri(png):
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def run_probe(output):
    """Fetch the same data as the scheduled workflow; credentials come from the environment."""
    command = [sys.executable, str(ROOT / "acfreedom_energy_probe.py"), "--non-interactive",
               "--hourly-days", "14", "--output", str(output)]
    try:
        return subprocess.run(command, cwd=ROOT, timeout=900).returncode
    except subprocess.TimeoutExpired:
        return 1


class Dashboard:
    def __init__(self, environment, fetch=run_probe):
        self.price, self.location = mail.report_settings(environment)
        self.username = environment.get("DASHBOARD_USERNAME") or "aux"
        self.password = environment.get("DASHBOARD_PASSWORD") or ""
        self.interval = max(15, int(environment.get("DASHBOARD_REFRESH_MINUTES") or 60)) * 60
        self.fetch = fetch
        self.workdir = Path(tempfile.mkdtemp(prefix="aux-dashboard-"))
        self.lock = threading.Lock()
        self.page = self.csv = self.updated = None
        self.attempted = None  # monotonic time of the last fetch; None until the first one
        self.refreshing = False
        self.failed = self.good = False

    def stale(self):
        return self.attempted is None or time.monotonic() - self.attempted >= self.interval

    def start_refresh(self, manual=False):
        with self.lock:
            if self.refreshing or (manual and self.attempted is not None
                                   and time.monotonic() - self.attempted < MIN_MANUAL_GAP):
                return False
            self.refreshing = True
            self.attempted = time.monotonic()
        threading.Thread(target=self.refresh, daemon=True).start()
        return True

    def refresh(self):
        output = self.workdir / f"run-{time.time_ns()}"
        with self.lock:
            self.refreshing, self.attempted = True, time.monotonic()
        try:
            code = self.fetch(output)
            page, csv_bytes = self.render(output, "success" if code in (0, 2) else "failure")
            with self.lock:
                self.failed = code not in (0, 2)
                # A failed fetch never replaces data that was fetched successfully earlier.
                if not self.failed or not self.good:
                    self.page, self.csv, self.good = page, csv_bytes, not self.failed
                    self.updated = datetime.now(ZoneInfo("Europe/Budapest"))
        except Exception as exc:  # keep serving the last good page; the next timer tick retries
            print(f"Dashboard frissítési hiba: {type(exc).__name__}", file=sys.stderr)
            with self.lock:
                self.failed = True
        finally:
            for old in self.workdir.iterdir():
                if old != output:
                    shutil.rmtree(old, ignore_errors=True)
            with self.lock:
                self.refreshing = False

    def render(self, output, status):
        rows, summary, csv_path, total, stats, generated_at = mail.load_report(output, self.location)
        images = {"logo": data_uri((ROOT / "assets" / "aux-logo.png").read_bytes())}
        images.update({key: data_uri(mail.RENDERERS[key][0](stats)) for key in mail.report_images(stats)})
        page = mail.html_report(stats, total, self.price, images, status, "dashboard", generated_at,
                                banner=BANNER, attachment=False)
        page = page.replace("<head>", "<head><title>AUX Aura energia</title>", 1)
        return page, csv_path.read_bytes() if csv_path and csv_path.exists() else None

    def banner(self):
        next_at = "" if self.refreshing else f" · következő automatikus frissítés kb. {self.interval // 60} percen belül"
        state = ("Frissítés folyamatban, néhány perc múlva töltsd újra az oldalt." if self.refreshing else
                 "A legutóbbi lekérés sikertelen volt; a korábbi adatok látszanak." if self.failed and self.good else
                 "A lekérés sikertelen. Ellenőrizd a Render ACFREEDOM_* beállításait és a szolgáltatás naplóját."
                 if self.failed else "")
        link = "color:#004d9f;font-weight:bold;"
        csv_link = f'<a href="/energy_daily.csv" style="{link}">Napi adatok CSV-ben</a> · ' if self.csv else ""
        return (f'<div style="max-width:640px;margin:16px auto 0;padding:10px 14px;background:#ffffff;border-radius:10px;'
                f'font-size:13px;line-height:1.6;color:#1e293b;">Adatok lekérve: <b>{self.updated:%Y. %m. %d. %H:%M}</b>'
                f'{next_at}<br>{csv_link}<form method="post" action="/refresh" style="display:inline;margin:0;">'
                f'<button type="submit" style="border:0;background:none;padding:0;font:inherit;cursor:pointer;{link}">'
                f'Frissítés most</button></form>'
                + (f'<br><span style="color:#a32929;">{escape(state)}</span>' if state else "") + "</div>")

    def authorized(self, header):
        if not header or not header.startswith("Basic "):
            return False
        try:
            username, _, password = base64.b64decode(header[6:]).decode("utf-8").partition(":")
        except ValueError:
            return False
        return (hmac.compare_digest(username.encode(), self.username.encode())
                & hmac.compare_digest(password.encode(), self.password.encode()))

    def watch(self):
        while True:
            if self.stale():
                self.start_refresh()
            time.sleep(60)


LOADING = ('<!DOCTYPE html><html lang="hu"><head><meta charset="utf-8"><meta http-equiv="refresh" content="15">'
           '<meta name="viewport" content="width=device-width, initial-scale=1"><title>AUX Aura energia</title></head>'
           '<body style="font-family:Arial,sans-serif;background:#eef2f7;color:#0b2a4a;padding:40px 16px;text-align:center;">'
           '<h1 style="font-size:20px;">Az adatok lekérése folyamatban</h1>'
           '<p>Az AUX felhőből a teljes időszak letöltése 1–2 percig tart. Az oldal magától frissül.</p></body></html>')


def handler_for(dashboard):
    class Handler(BaseHTTPRequestHandler):
        def send(self, status, body, content_type="text/html; charset=utf-8", headers=None):
            body = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for name, value in {**SECURITY_HEADERS, **(headers or {})}.items():
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def guard(self):
            if not dashboard.password:
                self.send(503, "A DASHBOARD_PASSWORD környezeti változó nincs beállítva.", "text/plain; charset=utf-8")
                return False
            if not dashboard.authorized(self.headers.get("Authorization")):
                self.send(401, "Bejelentkezés szükséges.", "text/plain; charset=utf-8",
                          {"WWW-Authenticate": 'Basic realm="AUX Aura energia", charset="UTF-8"'})
                return False
            return True

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/healthz":
                return self.send(200, "ok", "text/plain; charset=utf-8")
            if not self.guard():
                return
            if path == "/":
                if dashboard.stale():
                    dashboard.start_refresh()
                with dashboard.lock:
                    page = dashboard.page and dashboard.page.replace(BANNER, dashboard.banner(), 1)
                return self.send(200, page or LOADING)
            if path == "/energy_daily.csv" and dashboard.csv:
                return self.send(200, dashboard.csv, "text/csv; charset=utf-8",
                                 {"Content-Disposition": 'attachment; filename="energy_daily.csv"'})
            self.send(404, "Nem található.", "text/plain; charset=utf-8")

        do_HEAD = do_GET

        def do_POST(self):
            if self.path != "/refresh":
                return self.send(404, "Nem található.", "text/plain; charset=utf-8")
            if not self.guard():
                return
            dashboard.start_refresh(manual=True)
            self.send(303, "", headers={"Location": "/"})

        def log_message(self, format, *args):
            pass  # request lines would land in the hosting provider's logs; nothing there is needed

    return Handler


def main():
    dashboard = Dashboard(os.environ)
    if not dashboard.password:
        print("Figyelem: DASHBOARD_PASSWORD nincs beállítva; az oldal nem jelenít meg adatot.", file=sys.stderr)
    threading.Thread(target=dashboard.watch, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT") or 8000)), handler_for(dashboard))
    print(f"Dashboard: http://0.0.0.0:{server.server_port}/")
    server.serve_forever()


if __name__ == "__main__":
    main()
