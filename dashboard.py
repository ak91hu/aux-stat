"""Public web dashboard of the AUX energy report, refreshed from the AUX cloud on a timer (Render web service)."""
from __future__ import annotations

import base64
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
IMAGE_DPI = 480  # 6-inch figures → 2880 px wide, sharp when zoomed in
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Robots-Tag": "noindex, nofollow",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; "
                               "form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
}
# The report is an email layout; on the web it gets a wider column, larger pictures and the zoom lightbox.
STYLE = """<style>
body>table table[width="640"]{max-width:960px!important}
.zoomable img{max-width:100%!important;cursor:zoom-in;border-radius:6px;transition:box-shadow .2s}
.zoomable:hover img{box-shadow:0 0 0 3px #b9d0ec}
.zoom{display:none;position:fixed;inset:0;z-index:10;overflow:auto;padding:52px 12px 16px;box-sizing:border-box;
background:rgba(11,42,74,.94)}
.zoom:target{display:block}
.zoom img{display:block;margin:0 auto;width:100%;max-width:2880px;height:auto;background:#fff;border-radius:8px;cursor:zoom-in}
.zoom-close{position:fixed;top:6px;right:18px;color:#fff;font:40px/1 Arial,sans-serif;text-decoration:none}
.zoom-hint{margin:10px auto 0;max-width:960px;color:#c9d9ec;font:13px/1.5 Arial,sans-serif;text-align:center}
</style>"""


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
        self.interval = max(15, int(environment.get("DASHBOARD_REFRESH_MINUTES") or 60)) * 60
        self.fetch = fetch
        self.workdir = Path(tempfile.mkdtemp(prefix="aux-dashboard-"))
        self.lock = threading.Lock()
        self.page = self.csv = self.updated = None
        self.images = {}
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
            page, csv_bytes, images = self.render(output, "success" if code in (0, 2) else "failure")
            with self.lock:
                self.failed = code not in (0, 2)
                # A failed fetch never replaces data that was fetched successfully earlier.
                if not self.failed or not self.good:
                    self.page, self.csv, self.images, self.good = page, csv_bytes, images, not self.failed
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
        images = {key: mail.RENDERERS[key][0](stats, IMAGE_DPI) for key in mail.report_images(stats)}
        version = time.time_ns()
        sources = {"logo": data_uri((ROOT / "assets" / "aux-logo.png").read_bytes()),
                   **{key: f"/img/{key}.png?v={version}" for key in images}}
        page = mail.html_report(stats, total, self.price, sources, status, "dashboard", generated_at,
                                banner=BANNER, attachment=False, zoom=True)
        page = page.replace("<head>", "<head><title>AUX Aura energia</title>", 1).replace("</head>", STYLE + "</head>", 1)
        return page, csv_path.read_bytes() if csv_path and csv_path.exists() else None, images

    def banner(self):
        next_at = "" if self.refreshing else f" · következő automatikus frissítés kb. {self.interval // 60} percen belül"
        state = ("Frissítés folyamatban, néhány perc múlva töltsd újra az oldalt." if self.refreshing else
                 "A legutóbbi lekérés sikertelen volt; a korábbi adatok látszanak." if self.failed and self.good else
                 "A lekérés sikertelen. Ellenőrizd a Render ACFREEDOM_* beállításait és a szolgáltatás naplóját."
                 if self.failed else "")
        link = "color:#004d9f;font-weight:bold;"
        csv_link = f'<a href="/energy_daily.csv" style="{link}">Napi adatok CSV-ben</a> · ' if self.csv else ""
        return (f'<div style="max-width:960px;margin:16px auto 0;padding:10px 14px;background:#ffffff;border-radius:10px;'
                f'font-size:13px;line-height:1.6;color:#1e293b;">Adatok lekérve: <b>{self.updated:%Y. %m. %d. %H:%M}</b>'
                f'{next_at}<br>{csv_link}<form method="post" action="/refresh" style="display:inline;margin:0;">'
                f'<button type="submit" style="border:0;background:none;padding:0;font:inherit;cursor:pointer;{link}">'
                f'Frissítés most</button></form>'
                + (f'<br><span style="color:#a32929;">{escape(state)}</span>' if state else "") + "</div>")

    def watch(self):
        while True:
            if self.stale():
                self.start_refresh()
            time.sleep(60)


# Bars of a little consumption chart rise and fall in turn while the cloud download runs.
LOADING = """<!DOCTYPE html><html lang="hu"><head><meta charset="utf-8"><meta http-equiv="refresh" content="10">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>AUX Aura energia · betöltés</title><style>
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#0b2a4a;
font-family:Arial,Helvetica,sans-serif;color:#fff;text-align:center}
.card{padding:32px 20px;max-width:420px}
.chart{display:flex;align-items:flex-end;justify-content:center;gap:8px;height:120px;margin:0 auto 28px}
.chart span{width:18px;height:100%;border-radius:5px 5px 2px 2px;background:linear-gradient(#78a5db,#004d9f);
transform-origin:bottom;animation:grow 1.4s ease-in-out infinite}
.chart span:nth-child(2){animation-delay:.1s}.chart span:nth-child(3){animation-delay:.2s}
.chart span:nth-child(4){animation-delay:.3s}.chart span:nth-child(5){animation-delay:.4s}
.chart span:nth-child(6){animation-delay:.5s}.chart span:nth-child(7){animation-delay:.6s}
@keyframes grow{0%,100%{transform:scaleY(.15);opacity:.55}50%{transform:scaleY(1);opacity:1}}
.track{height:6px;margin:22px auto 0;width:220px;border-radius:3px;background:#1d4470;overflow:hidden}
.track i{display:block;height:100%;width:40%;border-radius:3px;background:#b9d0ec;animation:slide 1.6s ease-in-out infinite}
@keyframes slide{0%{transform:translateX(-100%)}100%{transform:translateX(250%)}}
h1{margin:0 0 10px;font-size:22px}p{margin:0;color:#c9d9ec;font-size:14px;line-height:1.6}
@media (prefers-reduced-motion:reduce){.chart span,.track i{animation:none}}
</style></head><body><div class="card" role="status">
<div class="chart" aria-hidden="true"><span></span><span></span><span></span><span></span><span></span><span></span><span></span></div>
<h1>Adatok letöltése folyamatban…</h1>
<p>A klíma teljes fogyasztási adatsorát töltjük le az AUX felhőből. Ez 1–2 percig tart; az oldal magától frissül.</p>
<div class="track" aria-hidden="true"><i></i></div></div></body></html>"""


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

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/healthz":
                return self.send(200, "ok", "text/plain; charset=utf-8")
            if path == "/":
                if dashboard.stale():
                    dashboard.start_refresh()
                with dashboard.lock:
                    page = dashboard.page and dashboard.page.replace(BANNER, dashboard.banner(), 1)
                return self.send(200, page or LOADING)
            if path == "/energy_daily.csv" and dashboard.csv:
                return self.send(200, dashboard.csv, "text/csv; charset=utf-8",
                                 {"Content-Disposition": 'attachment; filename="energy_daily.csv"'})
            if path.startswith("/img/") and path.endswith(".png"):
                image = dashboard.images.get(path[5:-4])
                if image:
                    return self.send(200, image, "image/png")
            self.send(404, "Nem található.", "text/plain; charset=utf-8")

        do_HEAD = do_GET

        def do_POST(self):
            if self.path != "/refresh":
                return self.send(404, "Nem található.", "text/plain; charset=utf-8")
            dashboard.start_refresh(manual=True)
            self.send(303, "", headers={"Location": "/"})

        def log_message(self, format, *args):
            pass  # request lines are not needed in the hosting provider's logs

    return Handler


def main():
    dashboard = Dashboard(os.environ)
    threading.Thread(target=dashboard.watch, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT") or 8000)), handler_for(dashboard))
    print(f"Dashboard: http://0.0.0.0:{server.server_port}/")
    server.serve_forever()


if __name__ == "__main__":
    main()
