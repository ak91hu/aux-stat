"""Public web dashboard of the AUX energy report, refreshed from the AUX cloud on a timer (Render web service)."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

import send_energy_email as mail

ROOT = Path(__file__).resolve().parent
BANNER = "<!--dashboard-banner-->"
MIN_MANUAL_GAP = 300  # seconds between "refresh now" requests, so the cloud account is not hammered
STYLE = (ROOT / "assets" / "dashboard.css").read_text(encoding="utf-8")
SCRIPT = (ROOT / "assets" / "dashboard.js").read_text(encoding="utf-8")
SCRIPT_HASH = base64.b64encode(hashlib.sha256(SCRIPT.encode("utf-8")).digest()).decode("ascii")
LOGO = (ROOT / "assets" / "aux-logo.svg").read_text(encoding="utf-8").replace("#004D9F", "currentColor") \
    .replace("<svg ", '<svg class="logo" role="img" aria-label="AUX" ', 1)
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Robots-Tag": "noindex, nofollow",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": f"default-src 'none'; script-src 'sha256-{SCRIPT_HASH}'; style-src 'unsafe-inline'; "
                               "form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
}


def number(value):
    return None if value is None else round(float(value), 4)


def chart_data(stats, price):
    """Everything the page's script draws, as plain numbers; an unknown value is None, never 0."""
    model, temperatures, reported = stats["signature"], stats["temperatures"], stats["reported"]
    first, yesterday = stats["first_day"], stats["yesterday"]
    days = []
    for offset in range((yesterday - first).days + 1):
        day = first + timedelta(days=offset)
        temperature = temperatures.get(day)
        days.append({"d": day.isoformat(), "v": number(stats["known"].get(day)), "s": stats["statuses"].get(day, "no_data"),
                     "t": number(temperature),
                     "e": number(mail.signature_kwh(model, temperature)) if model and temperature is not None else None})
    colors = {mail.LEVELS[1]: "band", mail.LEVELS[2]: "soft", mail.LEVELS[3]: "mid", mail.BRAND: "accent"}
    steps = []
    for label, hint, start, end, _, color in mail.weekly_steps(stats):
        kind = {"band": "range", "mid": "effect"}.get(colors[color], "total")
        value = {mail.weather_cause: stats["weather_effect"], mail.usage_cause: stats["usage_effect"]} if kind == "effect" else {}
        value = next((effect for cause, effect in value.items() if cause(stats) == label), end)
        steps.append({"label": label, "hint": hint.split(";")[0], "brief": hint.split(" · ")[0] if kind == "total" else "",
                      "start": number(start), "end": number(end), "value": number(value), "kind": kind, "color": colors[color]})
    weeks = [{"d": day.isoformat(), "v": number(actual), "e": number(expected), "t": number(temperature), "next": False}
             for day, actual, expected, temperature in stats["weather_weeks"]]
    if weeks and stats["forecast"]:
        average = sum(temperature for _, temperature, _ in stats["forecast"]) / len(stats["forecast"])
        weeks.append({"d": stats["report_date"].isoformat(), "v": None, "e": number(stats["forecast_total"]),
                      "t": number(average), "next": True})

    def running_total(start, last):
        totals, total = [], 0
        for offset in range((last - start).days + 1):
            total += reported.get(start + timedelta(days=offset), 0)
            totals.append(number(total))
        return totals

    # The 30-day average of a day counts only when nearly all of its days were measured.
    trend = []
    for offset in range(29, (yesterday - first).days + 1):
        day = first + timedelta(days=offset)
        values = [reported[past] for back in range(30) if (past := day - timedelta(days=back)) in reported]
        trend.append({"d": day.isoformat(), "v": number(sum(values) / len(values)) if len(values) >= 25 else None})

    month_start, previous_end = yesterday.replace(day=1), stats["previous_month_last"]
    previous_start = previous_end.replace(day=1)
    return {
        "price": float(price or mail.DISCOUNTED_PRICE), "standby": float(mail.STANDBY), "days": days, "steps": steps, "weeks": weeks,
        "trend": trend if sum(point["v"] is not None for point in trend) > 1 else [],
        "margin": number(mail.Z80 * model["rmse"] * 7 ** 0.5) if model else None,
        "model": {"base": model["base"], "heating": model["heating"], "cooling": model["cooling"],
                  "heat": model["heat_point"] if model["heating"] else None,
                  "cool": model["cool_point"] if model["cooling"] else None} if model else None,
        "forecast": [{"d": day.isoformat(), "t": number(temperature), "v": number(value)}
                     for day, temperature, value in stats["forecast"]],
        "hours": [{"d": day.isoformat(), "h": [number(value) for value in hours] if (hours := stats["hours"].get(day)) else None,
                   "ranges": mail.on_ranges(hours) if hours else ""} for day in stats["recent"]] if stats["hours"] else [],
        "profile": [number(value) for value in stats["hour_profile"]],
        "hourLimits": [float(limit) for limit in mail.HOUR_LIMITS], "dayLimits": [float(limit) for limit in mail.DAY_LIMITS],
        "months": [{"m": f"{month['month']:%Y-%m}", "name": f"{month['month'].year}. {mail.MONTH_NAMES[month['month'].month - 1]}",
                    "total": number(month["total"]), "average": number(month["average"]), "days": month["days"],
                    "span": month["span"], "complete": month["complete"]} for month in stats["months"]],
        # A month with a missing day has no running total: the line would look like savings.
        "pace": {"name": mail.MONTH_NAMES[month_start.month - 1].capitalize(),
                 "previousName": mail.MONTH_NAMES[previous_start.month - 1].capitalize(),
                 "current": running_total(month_start, yesterday),
                 "previous": running_total(previous_start, previous_end)
                 if stats["previous_month_first"] == previous_start and stats["previous_month_days"] == previous_end.day else [],
                 "projection": number(stats["projection"]),
                 "length": ((month_start + timedelta(days=32)).replace(day=1) - month_start).days}
        if stats["month_first"] == month_start and stats["monthly_days"] == stats["monthly_span"] else None,
    }


def chart_card(key, title, size="", lead="", note="", table=True):
    tools = '<button type="button" data-act="table" aria-pressed="false">Táblázat</button>' if table else ""
    return (f'<section class="card {size}" data-chart="{key}"><header><h3>{title}</h3><div class="tools">{tools}'
            f'<button type="button" data-act="zoom">Nagyítás</button></div></header>'
            + (f'<p class="lead">{lead}</p>' if lead else "")
            + '<div class="legend"></div><div class="plot"></div>' + (f'<p class="note">{note}</p>' if note else "") + "</section>")


def switch(label, name, options, chosen):
    return (f'<div class="switch" role="group" aria-label="{label}">' + "".join(
        f'<button type="button" data-{name}="{value}" aria-pressed="{"true" if value == chosen else "false"}">{text}</button>'
        for value, text in options) + "</div>")


def tile(title, value, unit, hint):
    return f'<div class="tile"><span>{escape(title)}</span><strong>{value} <small>{unit}</small></strong><span>{escape(hint)}</span></div>'


def page_html(stats, total, price):
    """The dashboard page: numbers and texts are in the HTML, the charts are drawn as SVG by assets/dashboard.js."""
    data, report_date, yesterday = chart_data(stats, price), stats["report_date"], stats["yesterday"]
    tiles = mail.key_tiles(stats, price)
    if stats["today_partial"]:
        tiles.insert(0, ("Ma eddig", mail.display_number(stats["today_partial"]), "kWh",
                         f"{mail.cost_text(stats['today_partial'], price)} · a nap még tart"))
    if total is not None:
        tiles.append(("Telepítés óta", mail.display_number(total, 1), "kWh",
                      f"{mail.cost_text(total, price)} · {mail.hu_date(stats['first_day'], True)} óta"))
    effects = "<br>".join(escape(line) for line in (mail.weather_effect_line(stats), mail.weather_verdict(stats)) if line)
    hero = (f'<div class="hero"><b>Klíma energiafogyasztás</b><div>Utolsó 7 lezárt nap · '
            f'{mail.hu_range(report_date - timedelta(days=7), yesterday)}</div>'
            f'<div class="big">{mail.display_number(stats["weekly_total"])} <small>kWh</small></div>'
            f'<div>{mail.cost_text(stats["weekly_total"], price, market=True)}</div>'
            f'<div class="pill">{escape(mail.weekly_headline(stats))}</div><div>{effects}</div>'
            f'<div class="fine">{escape(mail.price_note(price))}</div></div>')

    groups = []
    week = [chart_card("steps", "Heti összehasonlítás", lead=escape(mail.weekly_trend(stats)),
                       note="<br>".join(escape(line) for line in mail.weather_lines(stats)))] if stats["known"] else []
    if stats["forecast"]:
        week.append(chart_card("forecast", "Előrejelzés · következő 7 nap", lead=escape(mail.forecast_summary(stats, price)),
                               note=escape(mail.forecast_detail(stats))))
    groups.append(("het", "Heti kép", "", week))
    if stats["known"]:
        options = [(30, "30 nap"), *([(90, "90 nap")] if len(data["days"]) > 30 else []), (0, "Teljes időszak")]
        filters = f'<div class="filters">Időszak {switch("Időszak", "days", options, 30)}</div><div class="facts" id="facts"></div>'
        cards = [
            chart_card("daily", "Napi fogyasztás", "full", note="Pont az alapvonalon: nem ment a klíma (0,1 kWh alatt). Kereszt: hiányzó adat."),
            chart_card("weekdays", "A hét napjai", "narrow", note="Átlagos napi fogyasztás a választott időszakban."),
            chart_card("list", "Napi lista", "wide", note="A fejlécre kattintva rendezhető.", table=False),
            chart_card("bands", "Napok megoszlása", "narrow" if data["trend"] else "full",
                       note="Hány nap esett az egyes napi fogyasztási sávokba (kWh) a választott időszakban. 0: nem ment a klíma.")]
        if data["trend"]:
            cards.append(chart_card("trend", "30 napos átlag alakulása", "wide",
                                    note="Minden pont az addigi 30 nap napi átlaga; így látszik a tartós változás. A teljes időszakot mutatja."))
        groups.append(("napok", "Napi adatok", filters, cards))
    if extra := mail.extra_rows(stats, price):
        tiles_html = "".join(tile(label, *value.partition(" ")[::2], hint) for label, value, hint in extra)
        groups.append(("statisztikak", "További statisztikák", f'<div class="facts stats">{tiles_html}</div>', []))
    if stats["hours"]:
        cards = [chart_card("hours", "Mikor volt bekapcsolva a klíma?", "wide", note="Az utolsó 14 lezárt nap óránként, a legfrissebb felül.")]
        if any(stats["hour_profile"]):
            cards.append(chart_card("profile", "Átlagos nap óránként", "narrow", lead=escape(mail.daypart_line(stats))))
        cards.append(chart_card("runtime", "Működési idő naponta", "wide" if data["profile"] and any(data["profile"]) else "full",
                                note="Hány órában fogyasztott áramot a klíma az utolsó 14 lezárt napon."))
        if any(stats["hour_profile"]):
            cards.append(chart_card("dayparts", "Napszakok", "narrow", note="Átlagos napi fogyasztás napszakonként, az utolsó 14 napból."))
        groups.append(("hasznalat", "Használat", "", cards))
    if data["weeks"]:
        groups.append(("idojaras", "Időjárás", "", [
            chart_card("weeks", "Heti fogyasztás az időjáráshoz mérve", "wide",
                       note="Ha az oszlop teteje a sávban van, a hét szokásos volt; ha felette, a klíma többet ment, mint hasonló időben máskor."),
            chart_card("scatter", "Hőmérséklet és fogyasztás", "narrow"),
            '<section class="card full"><h3>Mennyit számít az időjárás?</h3><p class="lead">'
            + "<br>".join(escape(line) for line in mail.signature_lines(stats, price)) + "</p></section>"]))
    if stats["known"]:
        current, previous, comparison = mail.month_labels(stats)
        lead = (f"{current}: <b>{mail.display_number(stats['monthly_total'])} kWh</b> · {previous.lower()}: "
                f"<b>{mail.display_number(stats['previous_month_total'])} kWh</b>")
        cards = [chart_card("months", "Havi fogyasztás", lead=lead,
                            note=("Az előző hónap azonos napjai: " if stats["month_comparable"] else "") + escape(comparison))]
        if data["pace"]:
            cards.append(chart_card("pace", "Hogy halad a hónap?", note="A hónap elejétől összeadott fogyasztás; "
                                    "a szaggatott vonal az előrejelzésből becsült folytatás."))
        records = "".join(f"<tr><td>{escape(label)}<small>{escape(hint)}</small></td><td>{value}</td></tr>"
                          for label, value, hint in mail.record_rows(stats))
        cards.append(chart_card("calendar", "Aktivitási naptár", "wide" if records else "full",
                                note="Egy négyzet egy nap, oszloponként egy hét hétfőtől vasárnapig."))
        if records:
            cards.append('<section class="card narrow records"><header><h3>Rekordok a telepítés óta</h3></header>'
                         f"<table><tbody>{records}</tbody></table></section>")
        groups.append(("honapok", "Hónapok és rekordok", "", cards))
    groups = [group for group in groups if group[2] or group[3]]
    quality = mail.missing_text(stats)
    details = "".join(f"<details><summary>{escape(label)}</summary><p>{escape(text)}</p></details>"
                      for label, text in mail.explanations(stats, price))
    credit = " · Időjárási adat: Open-Meteo.com (CC BY 4.0)" if stats["temperatures"] else ""
    nav = "".join(f'<a href="#{anchor}">{title}</a>' for anchor, title, _, _ in groups)
    bar = (f'<div class="bar"><nav aria-label="Szakaszok">{nav}</nav>'
           f'{switch("Diagramok egysége", "unit", (("kwh", "kWh"), ("ft", "Ft")), "kwh")}</div>') if groups else ""
    sections = mail.keep_together("".join(f'<h2 id="{anchor}">{title}</h2>{before}<div class="grid">{"".join(cards)}</div>'
                       for anchor, title, before, cards in groups))
    embedded = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    return f"""<!DOCTYPE html><html lang="hu"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>AUX Aura energia</title><style>{STYLE}</style></head><body><div class="wrap">{BANNER}
<main><div class="overview">{mail.keep_together(hero)}<div class="tiles">{mail.keep_together("".join(tile(*content) for content in tiles))}</div></div>
<noscript><p class="state">A diagramokhoz engedélyezd a JavaScriptet; a számok és a CSV anélkül is elérhetők.</p></noscript>
{bar}{sections}
<h2>Hogyan olvasd az adatokat?</h2><section class="card">{f"<p>{quality}</p>" if quality else ""}{details}</section></main>
<footer>Adatlefedettség: {mail.display_number(stats["coverage"])}% ({stats["known_days"]}/{stats["closed_days"]} lezárt nap){credit}</footer></div>
<div id="tip" role="status" hidden></div><dialog id="zoom" aria-label="Nagyított diagram"></dialog>
<script type="application/json" id="data">{embedded}</script><script>{SCRIPT}</script></body></html>"""


def run_probe(output):
    """Fetch the same data as the scheduled workflow; credentials come from the environment."""
    command = [sys.executable, str(ROOT / "acfreedom_energy_probe.py"), "--non-interactive",
               "--hourly-days", "14", "--output", str(output)]
    try:
        return subprocess.run(command, cwd=ROOT, timeout=900).returncode
    except subprocess.TimeoutExpired:
        return 1


def provided_temperatures(environment):
    """Temperatures from the daily weather workflow, for when this server's own requests are rejected."""
    try:
        return {date.fromisoformat(day): Decimal(value)
                for day, value in json.loads(environment.get("WEATHER_TEMPERATURES") or "{}").items()}
    except (ValueError, TypeError, AttributeError, InvalidOperation):
        print("Érvénytelen WEATHER_TEMPERATURES; a dashboard nem használja.", file=sys.stderr)
        return {}


class Dashboard:
    def __init__(self, environment, fetch=run_probe):
        self.price, self.location = mail.report_settings(environment)
        self.interval = max(15, int(environment.get("DASHBOARD_REFRESH_MINUTES") or 60)) * 60
        self.fetch = fetch
        self.workdir = Path(tempfile.mkdtemp(prefix="aux-dashboard-"))
        self.lock = threading.Lock()
        self.page = self.csv = self.updated = None
        self.attempted = None  # monotonic time of the last fetch; None until the first one
        self.refreshing = False
        self.failed = self.good = False
        self.temperatures = provided_temperatures(environment)  # replaced by each successful request
        self.weather_error = None  # cause of the failure while the temperatures do not cover the forecast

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
            page, csv_bytes = self.render(output)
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

    def weather(self, *request):
        """A failed weather request keeps the temperatures that were fetched successfully earlier."""
        try:
            self.temperatures, self.weather_error = mail.fetch_temperatures(*request), None
        except mail.WEATHER_ERRORS as exc:
            cause, last = mail.weather_failure(exc), request[3]
            self.weather_error = None if last in self.temperatures else cause
            print(f"Az időjárási adatok nem érhetők el ({cause}).", file=sys.stderr)
        return self.temperatures

    def render(self, output):
        _, _, csv_path, total, stats, _ = mail.load_report(output, self.location, self.weather)
        return page_html(stats, total, self.price), csv_path.read_bytes() if csv_path and csv_path.exists() else None

    def banner(self):
        state = ("Frissítés folyamatban; az oldal magától újratölt." if self.refreshing else
                 "A legutóbbi lekérés sikertelen volt; a korábbi adatok látszanak." if self.failed and self.good else
                 "A lekérés sikertelen. Ellenőrizd a Render ACFREEDOM_* beállításait és a szolgáltatás naplóját."
                 if self.failed else
                 f"Az időjárási adatok most nem frissíthetők ({self.weather_error}); "
                 + ("a korábbi hőmérsékletek látszanak." if self.temperatures else "az időjárási diagramok hiányoznak.")
                 if self.weather_error else "")
        csv_link = '<a class="button" href="/energy_daily.csv">CSV letöltése</a>' if self.csv else ""
        state = f'<p class="state"{" data-refreshing" if self.refreshing else ""}>{escape(state)}</p>' if state else ""
        return (f'<header class="top">{LOGO}<h1>Aura energia</h1><span class="updated">Adatok lekérve: <b>{self.updated:%Y. %m. %d. %H:%M}</b>'
                f' · automatikusan {self.interval // 60} percenként</span>{csv_link}'
                f'<form method="post" action="/refresh"><button type="submit">Frissítés most</button></form></header>{state}')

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
