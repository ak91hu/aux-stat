"""Send the AUX daily CSV and a Hungarian summary using authenticated TLS SMTP."""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import smtplib
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from html import escape
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo


# Bruttó lakossági áramárak 27% áfával és rendszerhasználati díjjal (MVM Next, 2026. november).
DISCOUNTED_PRICE = Decimal("36")  # A1 rezsicsökkentett ár a 2523 kWh/év keretig; területenként 35,3–36,4 Ft/kWh
MARKET_PRICE = Decimal("70.104")  # A1/A2 ár a kedvezményes keret felett
QUOTA_DAILY = Decimal("6.91")  # a 2523 kWh/év keret napi része az egész háztartásra
# One blue ramp for every data mark, slate for text; level 0 is "off" (0 kWh), 1–4 is more consumption.
INK, TEXT, SECONDARY, LINE, SURFACE = "#0b2a4a", "#1e293b", "#475569", "#e2e8f0", "#f6f9fc"
BRAND = "#004d9f"
LEVELS = ("#e3e9f1", "#b9d0ec", "#78a5db", "#3373bd", BRAND)
EMPTY_EDGE, BLANK = "#c3cedb", "blank"
STANDBY = Decimal("0.1")  # kWh/nap; ez alatt csak készenléti fogyasztás van (a mérő legkisebb lépése 0,03 kWh)
DAY_LIMITS = (Decimal(2), Decimal(5), Decimal(8))
HOUR_LIMITS = (Decimal("0.25"), Decimal("0.5"), Decimal(1))
# The Open-Meteo forecast API serves about 92 past days next to the forecast in one request.
SIGNATURE_WINDOW, SIGNATURE_MIN_DAYS, FORECAST_DAYS = 91, 21, 7
Z80 = 1.2816  # half-width of a two-sided 80% normal interval in standard deviations
STATUS_LABELS = {"reported": ("Jelentett", BRAND, "#e8f0fa"),
                 "partial": ("Részleges", SECONDARY, "#eef2f7"),
                 "no_data": ("Nincs adat", SECONDARY, "#eef2f7"),
                 "query_error": ("Lekérdezési hiba", "#a32929", "#fdf2f2"),
                 "not_queried": ("Nem lekérdezett", SECONDARY, "#eef2f7")}
STATUS_EXPLANATIONS = {
    "partial": "A nap még nem ért véget. Az érték csak a már lezárt órák fogyasztása, ezért még nőhet. Ez nem hiba.",
    "no_data": "A felhő nem adott kiolvasható fogyasztási értéket. Ez nem jelent 0 kWh-t; a nap kimarad a számításokból.",
    "query_error": "Az adat lekérése sikertelen volt, a napi fogyasztás ismeretlen. A nap kimarad a számításokból.",
    "not_queried": "A lekérdezés megszakadt, mielőtt ehhez a naphoz ért. Az érték ismeretlen, a nap kimarad a számításokból.",
}
STATISTICS_EXPLANATION = (
    "A napi átlag, medián, legnagyobb és legkisebb érték az utolsó 30 lezárt nap jelentett adataiból készül, "
    "így a régebbi, más évszakbeli napok nem torzítják. A még tartó mai nap kimarad. "
    "A napi 0,1 kWh alatti fogyasztás készenlét: beleszámít az összegekbe és az átlagokba, de az a nap nem számít "
    "használatnak."
)
SIGNATURE_EXPLANATION = (
    "A riport a klíma saját méréseiből (legfeljebb 90 nap) tanulja meg, hány fok alatt kezd fűteni vagy hány fok "
    "felett hűteni, és fokonként mennyivel nő ilyenkor a fogyasztás (töréspontos regresszió, ASHRAE Guideline 14). "
    "Ebből számolja, mennyi a szokásos fogyasztás egy adott hét időjárásában. A szokásos sávba a hetek kb. 80%-a esik; "
    "ami ezen belül van, az véletlen ingadozás is lehet. A heti változás időjárási része annyi, amennyit a "
    "hőmérséklet változása önmagában okozott volna; a használati rész minden más: bekapcsolt órák, beállított hőfok, "
    "véletlen ingadozás. Az utolsó 7 nap nem kerül bele a tanulásba, így a hét nem önmagához mér. A napi "
    "átlaghőmérséklet a nap legmagasabb és legalacsonyabb hőmérsékletének átlaga. Az összevetés csak akkor jelenik "
    "meg, ha van legalább 21 nap adat, és az időjárás a heti fogyasztás változásainak legalább felét megmagyarázza."
)
PROJECTION_EXPLANATION = (
    "A hónap eddig mért összege, plusz a hátralévő napok becslése: az időjárás-előrejelzéssel lefedett napokra a várható "
    "fogyasztás, a többire annak napi átlaga. Előrejelzés nélkül az utolsó 7 nap átlagával számol."
)
HOURS_EXPLANATION = (
    "Egy óra akkor számít bekapcsoltnak, ha abban az órában a klíma áramot fogyasztott. A felhő csak ezeket az órákat "
    "adja vissza, és az óránkénti értékek összege megegyezik a napi fogyasztással; a többi órában a klíma ki volt kapcsolva. "
    "Ha egy nap összesen 0,1 kWh-nál kevesebb fogyott, az készenlét, és egyetlen órája sem számít bekapcsoltnak."
)
MONTHS = ("jan.", "febr.", "márc.", "ápr.", "máj.", "jún.", "júl.", "aug.", "szept.", "okt.", "nov.", "dec.")
MONTH_NAMES = ("január", "február", "március", "április", "május", "június", "július", "augusztus",
               "szeptember", "október", "november", "december")
WEEKDAYS = ("H", "K", "Sze", "Cs", "P", "Szo", "V")
WEEKDAY_ON = ("hétfőn", "kedden", "szerdán", "csütörtökön", "pénteken", "szombaton", "vasárnap")
DAYPARTS = (("éjjel (0–6 óra)", 0), ("délelőtt (6–12 óra)", 6), ("délután (12–18 óra)", 12), ("este (18–24 óra)", 18))
TRIGGERS = {"schedule": "ütemezett indítás", "workflow_dispatch": "kézi indítás"}
H2 = f"margin:0 0 8px;font-size:19px;line-height:1.3;color:{INK};"
MUTED = f"margin:12px 0 0;font-size:13px;color:{SECONDARY};line-height:1.6;"
SMALL = f"font-size:12px;color:{SECONDARY};line-height:1.6;"
# Pictures shrink to about 300 px on a phone, so they are drawn at that size: 1 pt of text is about 1 px there.
CHART_WIDTH, CHART_FONT = 4.2, 9.5


def measurement(row):
    try:
        value = Decimal(row.get("consumption_kwh", ""))
        return value if value.is_finite() and value >= 0 else None
    except InvalidOperation:
        return None


def display_number(value, places=2):
    return f"{Decimal(str(value)):.{places}f}".replace(".", ",") if value is not None else "—"


def signed(value, places=1):
    return ("−" if value < 0 else "+") + display_number(abs(value), places)


def more_or_less(difference, change):
    amount = f"{round(abs(change))}%-kal" if change is not None else f"{display_number(abs(difference), 1)} kWh-val"
    return f"{amount} {'kevesebb' if difference < 0 else 'több'}"


def display_huf(value):
    return f"{int(value.quantize(Decimal(1))):,}".replace(",", " ") + " Ft"


def display_celsius(value):
    text = f"{value:.1f}"
    return ("0.0" if text == "-0.0" else text).replace(".", ",").replace("-", "−") + " °C"


def cost_text(kwh, price, market=False):
    if kwh is None:
        return ""
    text = f"≈ {display_huf(kwh * (price or DISCOUNTED_PRICE))}"
    return f"{text} (keret felett ≈ {display_huf(kwh * MARKET_PRICE)})" if market and not price else text


def price_note(price):
    if price:
        return f"Számolt ár: {display_number(price)} Ft/kWh (beállított ár) · alapdíj nélkül"
    return (f"Számolt ár: {display_number(DISCOUNTED_PRICE)} Ft/kWh (rezsicsökkentett A1, bruttó) · "
            f"keret felett: {display_number(MARKET_PRICE)} Ft/kWh · alapdíj nélkül")


def level(value, limits):
    if value is None:
        return None
    return 0 if value == 0 else 1 + sum(value > limit for limit in limits)


def level_labels(limits, zero, unit):
    edges = [str(limit).replace(".", ",") for limit in limits]
    return (zero, f"≤ {edges[0]}", f"{edges[0]}–{edges[1]}", f"{edges[1]}–{edges[2]}", f"> {edges[2]} {unit}")


def on_hours(hours):
    """Hours in use of one day; a day below the standby threshold has none."""
    return sum(value > 0 for value in hours) if sum(hours) >= STANDBY else 0


def on_ranges(hours):
    if not on_hours(hours):
        return ""
    ranges, start = [], None
    for hour in range(25):
        active = hour < 24 and hours[hour] > 0
        if active and start is None:
            start = hour
        elif not active and start is not None:
            ranges.append(f"{start}:00–{hour}:00")
            start = None
    return ", ".join(ranges)


def change_badge(change):
    if change is None:
        return ""
    if change == 0:
        return "→ 0,00%"
    return f"{'↓' if change < 0 else '↑'} {display_number(abs(change))}%"


def hu_date(day, year=False, weekday=False):
    text = f"{day.year}. " if year else ""
    text += f"{MONTHS[day.month - 1]} {day.day}."
    return f"{text}, {WEEKDAYS[day.weekday()]}" if weekday else text


def hu_range(first, last, year=False):
    if first == last:
        return hu_date(first, year)
    if first.year != last.year:
        return f"{hu_date(first, True)} – {hu_date(last, True)}"
    prefix = f"{first.year}. " if year else ""
    if first.month == last.month:
        return f"{prefix}{MONTHS[first.month - 1]} {first.day}–{last.day}."
    return f"{prefix}{hu_date(first)} – {hu_date(last)}"


def energy_signature(points):
    """Change-point energy signature (ASHRAE Guideline 14: 3P heating, 3P cooling or 5P), the form chosen by BIC.

    kWh/day = base + heating · max(0, heat_point − T) + cooling · max(0, T − cool_point), fitted on (day, T, kWh).
    """
    import numpy as np

    if len(points) < SIGNATURE_MIN_DAYS:
        return None
    days, temperature, kwh = zip(*points)
    temperature, kwh = (np.array([float(value) for value in values]) for values in (temperature, kwh))
    if np.ptp(temperature) < 5 or not kwh.any():
        return None
    count, best = len(kwh), None
    steps = np.arange(np.floor(temperature.min()), np.ceil(temperature.max()) + 0.25, 0.5)
    for heat in (-np.inf, *steps):
        for cool in (*steps, np.inf):
            if cool < heat:
                continue
            design = np.column_stack((np.ones(count), np.maximum(heat - temperature, 0), np.maximum(temperature - cool, 0)))
            active = (design[:, 1:] > 0).sum(axis=0)
            if ((active > 0) & (active < 5)).any():
                continue
            coefficients = np.linalg.lstsq(design, kwh, rcond=None)[0]
            if coefficients[0] < -1e-9 or (coefficients[1:][active > 0] <= 0).any():
                continue
            coefficients[1:][active == 0] = 0
            terms = int((active > 0).sum())
            error = float(((design @ coefficients - kwh) ** 2).sum())
            score = count * np.log(max(error, 1e-9) / count) + (1 + 2 * terms) * np.log(count)
            if best is None or score < best[0]:
                best = (score, terms, error, float(heat), float(cool), *map(float, coefficients))
    _, terms, error, heat, cool, base, heating, cooling = best
    if not terms:
        return None
    model = {"base": max(0.0, base), "heating": heating, "heat_point": heat, "cooling": cooling, "cool_point": cool,
             "rmse": (error / max(1, count - 1 - 2 * terms)) ** 0.5, "days": count}
    # The report judges weekly totals, where on/off habits average out, so the fit must explain 7-day sums.
    measured = dict(zip(days, zip(temperature, kwh)))
    sums = [(sum(measured[day][1] for day in week), sum(signature_kwh(model, measured[day][0]) for day in week))
            for week in ([first + timedelta(days=offset) for offset in range(7)] for first in days)
            if all(day in measured for day in week)]
    if len(sums) < 7:
        return None
    actual, expected = np.array(sums).T
    spread = float(((actual - actual.mean()) ** 2).sum())
    model["r2"] = 1 - float(((actual - expected) ** 2).sum()) / spread if spread else 0
    return model if model["r2"] >= 0.5 else None


def signature_kwh(model, temperature):
    temperature = float(temperature)
    return (model["base"] + model["heating"] * max(0.0, model["heat_point"] - temperature)
            + model["cooling"] * max(0.0, temperature - model["cool_point"]))


def kwh_decimal(value):
    return Decimal(f"{value:.4f}")


WEATHER_ERRORS = (OSError, ValueError, KeyError, TypeError)
WEATHER_RETRY_WAITS = (3, 15)  # seconds before the second and the third attempt


def weather_failure(exc):
    """Short cause for the log; never the request address, because that holds the location."""
    if isinstance(exc, urllib.error.HTTPError):
        cause = f"HTTP {exc.code}"
        if exc.code == 429:  # the service tells here whether the minutely, hourly or daily limit was reached
            try:
                cause += f": {json.loads(exc.read(1000))['reason']}"
            except WEATHER_ERRORS:
                pass
        return cause
    return type(exc.reason if isinstance(exc, urllib.error.URLError) else exc).__name__


def fetch_temperatures(latitude, longitude, first, last, timezone):
    """Daily mean of the Open-Meteo maximum and minimum; raises one of WEATHER_ERRORS after the last attempt."""
    query = urllib.parse.urlencode({"latitude": latitude, "longitude": longitude, "timezone": timezone,
                                    "daily": "temperature_2m_max,temperature_2m_min",
                                    "start_date": first.isoformat(), "end_date": last.isoformat()})
    for wait in (*WEATHER_RETRY_WAITS, None):
        try:
            with urllib.request.urlopen(f"https://api.open-meteo.com/v1/forecast?{query}", timeout=20) as response:
                daily = json.load(response)["daily"]
            return {date.fromisoformat(day): (Decimal(str(high)) + Decimal(str(low))) / 2
                    for day, high, low in zip(daily["time"], daily["temperature_2m_max"], daily["temperature_2m_min"])
                    if high is not None and low is not None}
        except WEATHER_ERRORS as exc:
            rejected = isinstance(exc, urllib.error.HTTPError) and exc.code < 500 and exc.code != 429
            if wait is None or rejected:
                raise
            time.sleep(wait)


def daily_temperatures(*request):
    """The report is still sent when the weather service fails."""
    try:
        return fetch_temperatures(*request)
    except WEATHER_ERRORS as exc:
        print(f"Az időjárási adatok nem érhetők el ({weather_failure(exc)}); a riport hőmérséklet nélkül készül.",
              file=sys.stderr)
        return {}


def percent_change(current, previous):
    return (current - previous) / previous * 100 if previous else None


def daily_statistics(rows, report_date, temperatures=None, hourly=None):
    temperatures, hourly = temperatures or {}, hourly or {}
    days = {date.fromisoformat(row["date"]): row for row in rows}
    closed = {day: row for day, row in days.items() if day < report_date}
    known = {day: value for day, row in closed.items()
             if row.get("status") in ("reported", "partial") and (value := measurement(row)) is not None}
    reported = {day: value for day, value in known.items() if closed[day].get("status") == "reported"}
    first_day = min(days) if days else report_date
    yesterday = report_date - timedelta(days=1)

    def period(first, last):
        span = [first + timedelta(days=offset) for offset in range((last - first).days + 1)]
        covered = [day for day in span if day in reported]
        total = sum((reported[day] for day in covered), Decimal(0)) if covered else None
        return total, len(covered), len(covered) == len(span)

    def mean_temperature(first):
        values = [temperatures[first + timedelta(days=offset)] for offset in range(7)
                  if first + timedelta(days=offset) in temperatures]
        return sum(values) / 7 if len(values) == 7 else None

    week_first = report_date - timedelta(days=7)
    week_total, week_days, week_complete = period(week_first, yesterday)
    previous_total, previous_days, previous_complete = period(report_date - timedelta(days=14),
                                                              report_date - timedelta(days=8))
    # Compare only two fully measured weeks; missing days must not look like savings.
    comparable = week_complete and previous_complete

    # The model learns from the days before the reported week, so the week is judged against its past, not itself.
    training = [(day, temperatures[day], value) for day, value in reported.items()
                if report_date - timedelta(days=SIGNATURE_WINDOW) <= day < week_first and day in temperatures]
    model = energy_signature(training)

    def expected_total(first):
        span = [first + timedelta(days=offset) for offset in range(7)]
        if model and all(day in temperatures for day in span):
            return kwh_decimal(sum(signature_kwh(model, temperatures[day]) for day in span))
        return None

    expected = expected_total(week_first) if week_complete else None
    margin = verdict = expected_change = weather_effect = None
    if expected is not None:
        margin = kwh_decimal(Z80 * model["rmse"] * 7 ** 0.5)
        difference = week_total - expected
        verdict = 0 if abs(difference) <= margin else 1 if difference > 0 else -1
        expected_change = percent_change(week_total, expected)
        previous_expected = expected_total(report_date - timedelta(days=14))
        # What the temperature change alone explains; the rest of the weekly change is how the unit was used.
        if comparable and previous_expected is not None:
            weather_effect = expected - previous_expected
    weeks = []
    for back in range(11, -1, -1):
        first = week_first - timedelta(days=7 * back)
        total, _, complete = period(first, first + timedelta(days=6))
        if first >= first_day and (value := expected_total(first)) is not None:
            weeks.append((first, total if complete else None, value, mean_temperature(first)))
    upcoming = [report_date + timedelta(days=offset) for offset in range(FORECAST_DAYS)]
    forecast = ([(day, temperatures[day], kwh_decimal(signature_kwh(model, temperatures[day]))) for day in upcoming]
                if model and all(day in temperatures for day in upcoming) else [])

    window_first = max(report_date - timedelta(days=30), first_day)
    window = {day: value for day, value in reported.items() if day >= window_first}
    nonzero = {day: value for day, value in window.items() if value >= STANDBY}
    peak_day = max(window, key=window.get) if window else None
    low_day = min(nonzero, key=nonzero.get) if nonzero else None

    month_start = yesterday.replace(day=1)
    month_first = max(month_start, first_day)
    month_total, month_days, month_complete = period(month_first, yesterday)
    previous_end = month_start - timedelta(days=1)
    previous_start = previous_end.replace(day=1)
    same_days = min(yesterday.day, previous_end.day)
    current_same = period(month_start, month_start.replace(day=same_days))
    previous_same = period(previous_start, previous_start.replace(day=same_days))
    month_comparable = month_first == month_start and current_same[2] and previous_same[2]
    previous_month_first = max(previous_start, first_day)
    previous_month = period(previous_month_first, previous_end)

    months = []
    cursor = first_day.replace(day=1)
    while closed and cursor <= yesterday:
        following = (cursor + timedelta(days=32)).replace(day=1)
        first, last = max(cursor, first_day), min(following - timedelta(days=1), yesterday)
        total, count, _ = period(first, last)
        months.append({"month": cursor, "total": total, "days": count, "span": (last - first).days + 1,
                       "complete": first == cursor and last == following - timedelta(days=1),
                       "average": total / count if count else None})
        cursor = following

    recent = [yesterday - timedelta(days=offset) for offset in range(14) if yesterday - timedelta(days=offset) >= first_day]
    hours = {}
    # The cloud lists only hours with consumption, so an hour without a record was an hour the unit was off.
    if any(day in hourly for day in recent):
        for day in recent:
            if day in hourly:
                hours[day] = [value or Decimal(0) for value in hourly[day]]
            elif reported.get(day) == 0:
                hours[day] = [Decimal(0)] * 24
    week_hours = [hours[day] for day in recent[:7] if day in hours]

    previous_hours = [hours[day] for day in recent[7:] if day in hours]
    measured_hours = [hours[day] for day in recent if day in hours]
    hour_profile = [sum(day[hour] for day in measured_hours) / len(measured_hours) for hour in range(24)] if measured_hours else []
    hours_on = sum(map(on_hours, measured_hours))
    hours_total = sum(sum(day) for day in measured_hours if on_hours(day))

    weekdays = []
    for weekday in range(7):
        values = [value for day, value in reported.items()
                  if day >= report_date - timedelta(days=56) and day.weekday() == weekday]
        weekdays.append((sum(values) / len(values) if values else None, len(values)))

    # Month to date plus the forecast; days past the forecast horizon count as its daily average.
    projection, remaining = None, 0
    if report_date.day > 1 and month_complete and (forecast or week_complete):
        remaining = ((month_start + timedelta(days=32)).replace(day=1) - report_date).days
        ahead = [value for *_, value in forecast[:remaining]]
        typical = sum(value for *_, value in forecast) / len(forecast) if forecast else week_total / 7
        projection = month_total + sum(ahead) + typical * (remaining - len(ahead))

    # Two 30-day averages are comparable only when nearly every day of both was measured.
    earlier = [value for day, value in reported.items() if window_first - timedelta(days=30) <= day < window_first]
    earlier_average = sum(earlier) / len(earlier) if len(earlier) >= 25 and len(window) >= 25 else None
    recent_days = [(day, value) for day, value in reported.items() if day >= report_date - timedelta(days=56)]
    workdays = [value for day, value in recent_days if day.weekday() < 5]
    weekends = [value for day, value in recent_days if day.weekday() >= 5]
    day_bands = [0] * len(LEVELS)
    for value in window.values():
        day_bands[level(value if value >= STANDBY else Decimal(0), DAY_LIMITS)] += 1
    with_weather = [day for day in reported if day in temperatures]
    coldest = min(with_weather, key=temperatures.get, default=None)

    starts, run, longest_run, previous_day = 0, 0, None, None
    for day in sorted(hours):
        if previous_day != day - timedelta(days=1):
            run = 0
        for hour, value in enumerate(hours[day]):
            if value > 0 and on_hours(hours[day]):
                starts += run == 0
                run += 1
                if longest_run is None or run >= longest_run[0]:
                    longest_run = (run, day, hour + 1)
            else:
                run = 0
        previous_day = day

    streak, longest = 0, None
    for day in sorted(reported):
        streak = (streak + 1 if day - timedelta(days=1) in reported else 1) if reported[day] >= STANDBY else 0
        if streak and (longest is None or streak >= longest[0]):
            longest = (streak, day)
    full_weeks = [(sum(reported[day + timedelta(days=offset)] for offset in range(7)), day) for day in reported
                  if all(day + timedelta(days=offset) in reported for offset in range(7))]
    records = {"day": max(((value, day) for day, value in reported.items() if value), default=None),
               "week": max((week for week in full_weeks if week[0]), default=None),
               "hour": max(((value, day, hour) for day in hours for hour, value in enumerate(hours[day]) if value), default=None),
               "streak": longest}

    today = days.get(report_date)
    today_value = measurement(today) if today and today.get("status") == "partial" else None
    return {
        "report_date": report_date, "yesterday": yesterday, "first_day": first_day,
        "known": known, "reported": reported, "temperatures": temperatures,
        "statuses": {day: row.get("status") for day, row in closed.items()},
        "window_first": window_first, "window_days": len(window),
        "window_span": max(0, (yesterday - window_first).days + 1),
        "average": sum(window.values()) / len(window) if window else None,
        "median": median(window.values()) if window else None,
        "peak": window[peak_day] if peak_day else None, "peak_date": peak_day,
        "minimum": nonzero[low_day] if low_day else None, "minimum_date": low_day,
        "active_days": len(nonzero), "zero_days": len(window) - len(nonzero),
        "weekly_total": week_total, "weekly_days": week_days,
        "weekly_previous_total": previous_total, "weekly_previous_days": previous_days,
        "weekly_difference": week_total - previous_total if comparable else None,
        "weekly_change": percent_change(week_total, previous_total) if comparable else None,
        "weekly_temperature": mean_temperature(week_first),
        "previous_temperature": mean_temperature(report_date - timedelta(days=14)),
        "signature": model, "weather_weeks": weeks,
        "expected_week": expected, "expected_margin": margin, "expected_verdict": verdict,
        "expected_change": expected_change, "weather_effect": weather_effect,
        "usage_effect": week_total - previous_total - weather_effect if weather_effect is not None else None,
        "forecast": forecast,
        "forecast_total": sum((value for *_, value in forecast), Decimal(0)) if forecast else None,
        "forecast_margin": kwh_decimal(Z80 * model["rmse"] * FORECAST_DAYS ** 0.5) if forecast else None,
        "month_first": month_first, "monthly_total": month_total, "monthly_days": month_days,
        "monthly_span": max(0, (yesterday - month_first).days + 1),
        "month_whole": report_date.day == 1,
        "month_compare_last": previous_start.replace(day=same_days),
        "month_compare_total": previous_same[0],
        "month_change": percent_change(current_same[0], previous_same[0]) if month_comparable else None,
        "month_comparable": month_comparable,
        "previous_month_first": previous_month_first, "previous_month_last": previous_end,
        "previous_month_total": previous_month[0], "previous_month_days": previous_month[1],
        "previous_month_span": max(0, (previous_end - previous_month_first).days + 1),
        "months": months[-12:],
        "closed_days": len(closed), "known_days": len(known),
        "coverage": Decimal(len(known) * 100) / len(closed) if closed else None,
        "missing": [(day, row.get("status")) for day, row in closed.items() if day not in known],
        "today_partial": today_value or None,
        "recent": recent, "hours": hours,
        "weekly_on_hours": sum(on_hours(day) for day in week_hours) if len(week_hours) == 7 else None,
        "weekly_on_days": sum(on_hours(day) > 0 for day in week_hours),
        "weekly_previous_on_hours": sum(map(on_hours, previous_hours)) if len(previous_hours) == 7 else None,
        "hour_profile": hour_profile, "on_average": hours_total / hours_on if hours_on else None,
        "dayparts": [(name, sum(hour_profile[first:first + 6]) / sum(hour_profile)) for name, first in DAYPARTS]
                    if any(hour_profile) else [],
        "weekdays": weekdays, "projection": projection, "projection_days": remaining, "records": records,
        "total_average": sum(reported.values()) / len(reported) if reported else None,
        "earlier_average": earlier_average,
        "workday_average": sum(workdays) / len(workdays) if workdays else None,
        "weekend_average": sum(weekends) / len(weekends) if weekends else None,
        "day_bands": day_bands, "over_quota_days": sum(value > QUOTA_DAILY for value in window.values()),
        "coldest_day": coldest,
        "daily_on_hours": hours_on / len(measured_hours) if measured_hours else None,
        "daily_starts": starts / len(measured_hours) if measured_hours else None, "longest_run": longest_run,
    }


def weekly_trend(stats):
    difference = stats["weekly_difference"]
    if difference is None:
        return "Még nem összehasonlítható: mindkét héthez 7/7 lezárt napi mérés szükséges."
    if difference == 0:
        return "→ Nincs változás · 0,00 kWh eltérés"
    direction, sign = ("↓ Csökkenés", "−") if difference < 0 else ("↑ Növekedés", "+")
    percent = (f"{sign}{display_number(abs(stats['weekly_change']))}%"
               if stats["weekly_change"] is not None else "százalék nem számítható: az előző hét 0 kWh")
    return f"{direction} · {percent} · {sign}{display_number(abs(difference))} kWh"


def weekly_headline(stats):
    difference = stats["weekly_difference"]
    if difference is None:
        return "Heti összehasonlítás még nem lehetséges: mindkét héthez 7/7 lezárt nap kell."
    if difference == 0:
        return "→ Ugyanannyi, mint az előző héten"
    sign = "−" if difference < 0 else "+"
    badge = change_badge(stats["weekly_change"]) or ("↓" if difference < 0 else "↑")
    return f"{badge} az előző héthez képest ({sign}{display_number(abs(difference))} kWh)"


def weather_verdict(stats):
    if stats["expected_week"] is None:
        return ""
    if stats["expected_verdict"] == 0:
        return "Az időjárást figyelembe véve szokásos hét"
    difference = stats["weekly_total"] - stats["expected_week"]
    return f"Az időjárást figyelembe véve {more_or_less(difference, stats['expected_change'])} a szokásosnál"


def weather_cause(stats):
    current, previous = stats["weekly_temperature"], stats["previous_temperature"]
    return "Hidegebb idő" if current < previous else "Melegebb idő" if current > previous else "Időjárás"


def usage_cause(stats):
    return f"{'Kevesebb' if stats['usage_effect'] < 0 else 'Több'} használat"


def weather_effect_line(stats):
    if stats["weather_effect"] is None:
        return ""
    cause = weather_cause(stats)
    return (f"Ebből kb. {signed(stats['weather_effect'])} kWh {'az' if cause == 'Időjárás' else 'a'} {cause.lower()}, "
            f"kb. {signed(stats['usage_effect'])} kWh a {usage_cause(stats).lower()} miatt")


def weather_lines(stats):
    lines = []
    if stats["weekly_temperature"] is not None and stats["previous_temperature"] is not None:
        lines.append(f"Napi átlaghőmérséklet: {display_celsius(stats['weekly_temperature'])} "
                     f"(előző hét: {display_celsius(stats['previous_temperature'])})")
    if stats["expected_week"] is not None:
        expected, margin = stats["expected_week"], stats["expected_margin"]
        lines.append(f"{weather_verdict(stats)}: ilyen időben kb. {display_number(expected, 1)} kWh a szokásos "
                     f"(általában {display_number(max(Decimal(0), expected - margin), 1)}–"
                     f"{display_number(expected + margin, 1)} kWh), a tényleges {display_number(stats['weekly_total'])} kWh")
    return lines


def forecast_summary(stats, price, market=False):
    if not stats["forecast"]:
        return ""
    return (f"Következő 7 nap ({hu_range(stats['report_date'], stats['forecast'][-1][0])}): várhatóan kb. "
            f"{display_number(stats['forecast_total'], 1)} kWh {cost_text(stats['forecast_total'], price, market)}")


def forecast_detail(stats):
    total, margin = stats["forecast_total"], stats["forecast_margin"]
    average = sum(temperature for _, temperature, _ in stats["forecast"]) / len(stats["forecast"])
    text = (f"Valószínű tartomány: {display_number(max(Decimal(0), total - margin), 1)}–"
            f"{display_number(total + margin, 1)} kWh · átlagosan {display_celsius(average)}")
    if stats["weekly_days"] == 7:
        difference = total - stats["weekly_total"]
        text += (" · nagyjából annyi, mint az utolsó 7 napban" if abs(difference) <= margin else
                 f" · kb. {more_or_less(difference, percent_change(total, stats['weekly_total']))}, mint az utolsó 7 napban")
    return text


def signature_lines(stats, price):
    model = stats["signature"]
    if not model:
        return []
    lines = []
    for slope, point, mode, side, direction in ((model["heating"], model["heat_point"], "fűteni", "alatt", "hidegebb"),
                                                (model["cooling"], model["cool_point"], "hűteni", "felett", "melegebb")):
        if slope > 0:
            value = kwh_decimal(slope)
            lines.append(f"A klíma kb. {display_celsius(point)} napi átlaghőmérséklet {side} kezd {mode}; ez {side} "
                         f"minden 1 fokkal {direction} napon kb. {display_number(value)} kWh-val ({cost_text(value, price)}-tal) "
                         f"fogyaszt többet")
    heat, cool = model["heating"] > 0, model["cooling"] > 0
    mild = (f"{display_celsius(model['heat_point'])} és {display_celsius(model['cool_point'])} között" if heat and cool
            else f"{display_celsius(model['heat_point'])} felett" if heat else f"{display_celsius(model['cool_point'])} alatt")
    lines.append(f"Enyhe időben ({mild}): kb. {display_number(kwh_decimal(model['base']))} kWh/nap")
    lines.append(f"A heti fogyasztás változásainak kb. {round(model['r2'] * 100)}%-a az időjárással magyarázható, "
                 f"a többi a használattól függ ({model['days']} nap adata alapján)")
    return lines


def month_labels(stats):
    yesterday = stats["yesterday"]
    current = MONTH_NAMES[yesterday.month - 1].capitalize() + (" (teljes hónap)" if stats["month_whole"] else " eddig")
    previous = MONTH_NAMES[stats["previous_month_last"].month - 1].capitalize() + " összesen"
    if stats["month_comparable"]:
        comparison = (f"{hu_range(stats['previous_month_last'].replace(day=1), stats['month_compare_last'])}: "
                      f"{display_number(stats['month_compare_total'])} kWh · {change_badge(stats['month_change'])}")
    elif stats["month_first"].day == 1 and stats["monthly_span"]:
        comparison = "Az előző hónap azonos napjaival nem összehasonlítható: valamelyik időszakban nincs minden napra adat."
    else:
        comparison = ""
    return current, previous, comparison


def explained_statuses(stats):
    statuses = {status for _, status in stats["missing"]} | ({"partial"} if stats["today_partial"] else set())
    return [(STATUS_LABELS[status][0], STATUS_EXPLANATIONS[status]) for status in STATUS_EXPLANATIONS if status in statuses]


def price_explanation(price):
    if price:
        return f"{display_number(price)} Ft/kWh beállított árral. A havi alapdíjat nem tartalmazza."
    return (f"rezsicsökkentett bruttó A1 árral ({display_number(DISCOUNTED_PRICE)} Ft/kWh; területtől függően "
            "35,30–36,40 Ft/kWh, rendszerhasználati díjjal és 27% áfával). A kedvezményes keret 2523 kWh/év, "
            "amelyet a szolgáltató naparányosan, napi 6,91 kWh-val számol az egész háztartásra; a felette lévő "
            f"fogyasztás ára {display_number(MARKET_PRICE)} Ft/kWh. Ha a háztartás többi fogyasztása már kimeríti a keretet, "
            "a klíma minden kWh-ja a magasabb áron számít: ezt mutatja a „keret felett” érték. "
            "A havi alapdíjat a becslés nem tartalmazza. Árak: MVM Next, 2026. november.")


def chart_days(stats):
    first = max(stats["first_day"], stats["yesterday"] - timedelta(days=30))
    return [first + timedelta(days=offset) for offset in range((stats["yesterday"] - first).days + 1)]


def chart_png(stats):
    """Render locally: the email never needs a public chart URL or external service."""
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    days, known, reported, temperatures = chart_days(stats), stats["known"], stats["reported"], stats["temperatures"]
    weather = [float(temperatures[day]) if day in temperatures else float("nan") for day in days]
    has_weather = any(day in temperatures for day in days)
    figure = Figure(figsize=(CHART_WIDTH, 3.9 if has_weather else 2.8), dpi=288, facecolor="white")
    FigureCanvasAgg(figure)
    if has_weather:
        axis, temperature_axis = figure.subplots(2, 1, sharex=True, gridspec_kw={"height_ratios": (3, 1.1)})
    else:
        axis, temperature_axis = figure.subplots(), None
    panels = [panel for panel in (axis, temperature_axis) if panel is not None]
    week_first = stats["report_date"] - timedelta(days=7)
    values = [float(known.get(day, 0)) for day in days]
    axis.bar(range(len(days)), values, width=0.72, zorder=3,
             color=[BRAND if day >= week_first else LEVELS[2] for day in days])
    for index, day in enumerate(days):
        if day not in known:
            axis.plot(index, 0, marker="x", color="#94a3b8", markersize=5, markeredgewidth=1.5, clip_on=False, zorder=4)
        elif known[day] < STANDBY:
            axis.plot(index, 0, marker="o", color=LEVELS[3], markersize=3, clip_on=False, zorder=4)
    rolling = []
    for day in days:
        window = [reported[day - timedelta(days=back)] for back in range(7) if day - timedelta(days=back) in reported]
        rolling.append(float(sum(window) / len(window)) if len(window) >= 5 else float("nan"))
    axis.plot(range(len(days)), rolling, color=INK, linewidth=1.8, solid_capstyle="round", zorder=5)
    if stats["average"] is not None:
        axis.axhline(float(stats["average"]), color=SECONDARY, linewidth=1, linestyle=(0, (4, 3)), zorder=2)
    peak = max((day for day in days if day in reported), key=lambda day: reported[day], default=None)
    if peak is not None and reported[peak] > 0:
        index = (peak - days[0]).days
        # Above the average line too, and away from the picture's edge, so nothing runs through the number.
        nearby = [value for value in rolling[max(0, index - 2):index + 3] + [float(stats["average"] or 0)] if value == value]
        value_label(axis, display_number(reported[peak]), min(max(index, 1.5), max(1.5, len(days) - 2.5)),
                    max(float(reported[peak]), *nearby))
    axis.set_ylim(0, max(values + [value for value in rolling if value == value] + [0.8]) * 1.14)
    axis.set_xlim(-0.6, len(days) - 0.4)
    axis.set_ylabel("kWh/nap", color=SECONDARY, fontsize=CHART_FONT)
    ticks = [(stats["report_date"] - timedelta(days=7 * week) - days[0]).days for week in range(5, 0, -1)]
    ticks = [tick for tick in ticks if 0 <= tick < len(days)]
    panels[-1].set_xticks(ticks, [hu_date(days[tick]) for tick in ticks])
    if temperature_axis is not None:
        temperature_axis.plot(range(len(days)), weather, color=SECONDARY, linewidth=1.5, marker="o", markersize=2.5)
        temperature_axis.set_ylabel("°C", color=SECONDARY, fontsize=CHART_FONT)
        low, high = min(value for value in weather if value == value), max(value for value in weather if value == value)
        temperature_axis.set_ylim(low - 2, high + 2)
    for panel in panels:
        style_axis(panel)
    figure.tight_layout(pad=0.6)
    return png(figure)


def value_label(axis, text, x, y):
    from matplotlib.patheffects import withStroke

    axis.annotate(text, (x, y), xytext=(0, 4), textcoords="offset points", ha="center", va="bottom", fontsize=CHART_FONT,
                  color=INK, fontweight="bold", zorder=6, path_effects=[withStroke(linewidth=3, foreground="white")])


def style_axis(panel, grid="y"):
    from matplotlib.ticker import MaxNLocator

    panel.yaxis.set_major_locator(MaxNLocator(nbins=5, integer=True))
    panel.grid(axis=grid, color=LINE, linewidth=0.6, zorder=0)
    panel.set_axisbelow(True)
    for side in ("top", "right", "left"):
        panel.spines[side].set_visible(False)
    panel.spines["bottom"].set_color("#cbd5e1")
    panel.tick_params(colors=SECONDARY, labelsize=CHART_FONT, length=0)


def png(figure):
    """A 64-colour palette keeps the flat chart colours sharp at about a third of the size of a full-colour PNG."""
    from PIL import Image

    stream, output = io.BytesIO(), io.BytesIO()
    figure.savefig(stream, format="png", facecolor="white")
    stream.seek(0)
    Image.open(stream).convert("RGB").quantize(64, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE) \
        .save(output, format="PNG", optimize=True)
    return output.getvalue()


def weather_png(stats):
    """Each week's total against what the unit usually uses in that week's weather; the dashed bar is the forecast."""
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    weeks, forecast = list(stats["weather_weeks"]), stats["forecast"]
    measured = len(weeks)
    if forecast:
        weeks.append((stats["report_date"], None, stats["forecast_total"],
                      sum(temperature for _, temperature, _ in forecast) / len(forecast)))
    margin = Z80 * stats["signature"]["rmse"] * 7 ** 0.5
    last_week = stats["report_date"] - timedelta(days=7)
    figure = Figure(figsize=(CHART_WIDTH, 3.0), dpi=288, facecolor="white")
    FigureCanvasAgg(figure)
    axis = figure.subplots()
    top = 0.0
    for index, (first, actual, expected, _) in enumerate(weeks):
        expected, low = float(expected), max(0.0, float(expected) - margin)
        axis.bar(index, expected + margin - low, bottom=low, width=0.86, color=LEVELS[0], zorder=1)
        if index >= measured:
            height = expected
            axis.bar(index, expected, width=0.56, facecolor="white", edgecolor=BRAND, linewidth=1.1,
                     linestyle=(0, (3, 2)), zorder=2)
        elif actual is not None:
            height = float(actual)
            axis.bar(index, height, width=0.56, color=BRAND if first == last_week else LEVELS[2], zorder=2)
        else:
            height = 0.0
            axis.plot(index, 0, marker="x", color="#94a3b8", markersize=5, markeredgewidth=1.5, clip_on=False, zorder=4)
        axis.hlines(expected, index - 0.38, index + 0.38, color=INK, linewidth=2, zorder=3)
        top = max(top, height, expected + margin)
        if first == last_week:
            value_label(axis, display_number(height, 1), index, max(height, expected + margin))
    # Every second week is named; neighbouring dates would run into each other.
    named = range((measured - 1) % 2, len(weeks), 2)
    axis.set_xticks(named, [f"{MONTHS[weeks[index][0].month - 1]}\n{weeks[index][0].day}.\n{str(round(weeks[index][3])).replace('-', '−')}°"
                            for index in named])
    axis.set_xlim(-0.6, len(weeks) - 0.4)
    axis.set_ylim(0, top * 1.12)
    axis.set_ylabel("kWh/hét", color=SECONDARY, fontsize=CHART_FONT)
    style_axis(axis)
    figure.tight_layout(pad=0.6)
    return png(figure)


def grid_png(cells, columns, rows, row_labels, column_labels, left, row_height=1.0):
    """Rounded cells in the style of a GitHub contribution graph; None has no data, BLANK is outside the record.

    column_labels maps (column, row) to the text above that cell.
    """
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.collections import PatchCollection
    from matplotlib.patches import FancyBboxPatch

    top, width = 1.7, left + columns + 0.2
    figure = Figure(figsize=(CHART_WIDTH, CHART_WIDTH * (rows * row_height + top + 0.1) / width), dpi=288, facecolor="white")
    FigureCanvasAgg(figure)
    axis = figure.add_axes((0, 0, 1, 1))
    axis.set_axis_off()
    axis.set_xlim(-left, columns + 0.2)
    axis.set_ylim(rows * row_height + 0.1, -top)
    squares = []
    for (column, row), value in cells.items():
        fill, edge = (("white", EMPTY_EDGE) if value is None else ("white", "#e6ebf1") if value == BLANK
                      else (LEVELS[value], "none"))
        squares.append(FancyBboxPatch((column + 0.1, row * row_height + 0.1), 0.8, row_height - 0.2,
                                      boxstyle="round,pad=0,rounding_size=0.15", linewidth=0.7, facecolor=fill, edgecolor=edge))
    axis.add_collection(PatchCollection(squares, match_original=True), autolim=False)
    for row, label in row_labels.items():
        axis.text(-0.3, (row + 0.5) * row_height, label, ha="right", va="center", fontsize=CHART_FONT, color=SECONDARY)
    for (column, row), label in column_labels.items():
        axis.text(column + 0.1, row * row_height - 0.3, label, ha="left", va="bottom", fontsize=CHART_FONT, color=SECONDARY)
    return png(figure)


def calendar_start(stats):
    return stats["yesterday"] - timedelta(days=stats["yesterday"].weekday() + 7 * 52)


def calendar_png(stats):
    """Two half-years under each other, so the month names have room; the older half only if it has data."""
    start, yesterday = calendar_start(stats), stats["yesterday"]
    half, gap = 26, 9
    skipped = half if stats["first_day"] >= start + timedelta(days=7 * half) else 0
    cells, months, weekdays = {}, {}, {}

    def place(column):
        return (column, 0) if column < half and not skipped else (column - half, 0 if skipped else gap)

    for offset in range(7 * skipped, (yesterday - start).days + 1):
        day = start + timedelta(days=offset)
        value = stats["known"].get(day)
        used = Decimal(0) if value is not None and value < STANDBY else value
        column, row = place(offset // 7)
        cells[(column, row + day.weekday())] = level(used, DAY_LIMITS) if day >= stats["first_day"] else BLANK
        weekdays.update({row: "H", row + 2: "Sze", row + 4: "P"})
        if day.day == 1:
            column, row = place((offset + 6) // 7)
            if column < half - 1:
                months[(column, row)] = MONTHS[day.month - 1]
    return grid_png(cells, half + 1, 7 if skipped else gap + 7, weekdays, months, 2.6)


def hours_png(stats):
    cells = {}
    for row, day in enumerate(stats["recent"]):
        hours = stats["hours"].get(day)
        for hour in range(24):
            cells[(hour, row)] = level(hours[hour] if on_hours(hours) else Decimal(0), HOUR_LIMITS) if hours else None
    return grid_png(cells, 24, len(stats["recent"]), {row: hu_date(day, weekday=True) for row, day in enumerate(stats["recent"])},
                    {(hour, 0): f"{hour}:00" for hour in range(0, 24, 6)}, 7.4, 1.5)


def legend_items(items):
    """Legends are text in the email, not part of the picture, so they stay readable when the picture shrinks."""
    marks = {"box": "width:11px;height:11px;border-radius:3px;border:1px solid {1};background:{0};",
             "line": "width:16px;height:3px;background:{0};", "dash": "width:16px;height:0;border-top:2px dashed {0};",
             "frame": "width:11px;height:11px;border:1px dashed {0};"}
    parts = []
    for kind, color, label, *edge in items:
        mark = (f'<b style="color:{color};">×</b>' if kind == "cross" else
                f'<span style="display:inline-block;{marks[kind].format(color, edge[0] if edge else color)}'
                f'vertical-align:middle;font-size:0;line-height:0;">&nbsp;</span>')
        parts.append(f'<span style="white-space:nowrap;">{mark}&nbsp;{escape(label)}</span>')
    return f'<p style="margin:10px 0 0;{SMALL}line-height:1.9;">{" &nbsp; ".join(parts)}</p>'


def legend_html(labels):
    return legend_items([("box", LEVELS[index], label) if index < len(LEVELS) else ("box", "#ffffff", label, EMPTY_EDGE)
                         for index, label in enumerate(labels)])


def bar_rows(rows):
    """(label, hint, value, value hint, bar): the bar has its own line, so long texts never squeeze the numbers."""
    return ('<table role="presentation" width="100%" cellspacing="0" cellpadding="0">' + "".join(
        f'<tr><td valign="top" style="padding:10px 10px 0 0;font-size:14px;line-height:1.5;"><b>{label}</b>'
        f'{f"""<br><span style="{SMALL}">{hint}</span>""" if hint else ""}</td>'
        f'<td align="right" valign="top" style="padding:10px 0 0;font-size:15px;line-height:1.5;white-space:nowrap;">{value}'
        f'{f"""<br><span style="{SMALL}">{value_hint}</span>""" if value_hint else ""}</td></tr>'
        f'<tr><td colspan="2" style="padding:5px 0 4px;">{drawn}</td></tr>'
        for label, hint, value, value_hint, drawn in rows) + "</table>")


def keep_together(html):
    """Non-breaking spaces between a number and its unit, and inside dates, so a line never ends between them."""
    html = re.sub(r"(\d|</b>) (?=(?:<span[^>]*>)?(?:kWh|Ft|óra|nap|napon)\b)", r"\1&nbsp;", html)
    html = re.sub(r"(≈|\bkb\.) (?=[\d+−<])", r"\1&nbsp;", html)
    return re.sub(rf"({'|'.join(map(re.escape, MONTHS))}) (?=\d)", r"\1&nbsp;", html)


def bar(fraction, color, height=10, start=0):
    """A bar from start to fraction of the width; a start above 0 makes a floating segment."""
    first, last = (max(0, min(100, round(value * 100))) for value in (start, fraction))
    offset = f'<td width="{first}%" style="font-size:0;line-height:0;">&nbsp;</td>' if first else ""
    filled = (f'<td width="{last - first}%" style="height:{height}px;background:{color};border-radius:3px;'
              f'font-size:0;line-height:0;">&nbsp;</td>') if last > first else ""
    return (f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0"><tr>{offset}{filled}'
            f'<td style="font-size:0;line-height:0;">&nbsp;</td></tr></table>')


def columns(values, labels, color, height=70, captions=None):
    """Upright bars built from table cells, so they show even when the mail client blocks pictures."""
    top = max((value for value in values if value is not None), default=0)
    width = f"{100 / len(values):.2f}%"
    cells = "".join(
        f'<td width="{width}" valign="bottom" align="center" style="padding:0 2px;{SMALL}">{captions[index] if captions else ""}'
        f'<div style="height:{max(2, round(float(value / top) * height)) if value and top else 1}px;'
        f'background:{(color if value else LEVELS[0])};border-radius:3px 3px 0 0;font-size:0;line-height:0;">&nbsp;</div></td>'
        for index, value in enumerate(values))
    span = len(values) // len(labels)
    names = "".join(f'<td colspan="{span}" align="{"center" if span == 1 else "left"}" style="padding:4px 2px 0;'
                    f'border-top:1px solid {EMPTY_EDGE};{SMALL}">{label}</td>' for label in labels)
    return (f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="table-layout:fixed;margin:10px 0 0;">'
            f'<tr>{cells}</tr><tr>{names}</tr></table>')


def tile(title, value, unit, hint, extra=""):
    about = '<span style="font-size:14px;">kb.</span> ' if value.startswith("kb. ") else ""
    return (f'<td width="49%" valign="top" style="padding:14px 12px;border-radius:10px;background:{SURFACE};">'
            f'<div style="font-size:13px;color:{SECONDARY};line-height:1.5;">{escape(title)}</div>'
            f'<div style="margin-top:6px;font-size:24px;color:{INK};line-height:1.3;">{about}<b>{value.removeprefix("kb. ")}</b> '
            f'<span style="font-size:14px;">{unit}</span></div>'
            f'<div style="margin-top:6px;{SMALL}">{escape(hint)}</div>{extra}</td>')


def tile_rows(cells):
    gap = '<td width="2%" style="font-size:0;line-height:0;">&nbsp;</td>'
    if len(cells) % 2:
        cells = [*cells[:-1], cells[-1].replace('width="49%"', 'colspan="3"', 1)]
    rows = [f'<tr>{gap.join(cells[index:index + 2])}</tr>' for index in range(0, len(cells), 2)]
    return ('<table role="presentation" width="100%" cellspacing="0" cellpadding="0"><tbody>'
            + '<tr><td colspan="3" height="8" style="height:8px;font-size:0;line-height:0;">&nbsp;</td></tr>'.join(rows)
            + "</tbody></table>")


def card(title, body, lead=""):
    """One white section of the email: title, the finding in one sentence, then the details."""
    lead = f'<p style="margin:0 0 14px;font-size:15px;line-height:1.6;color:{TEXT};">{lead}</p>' if lead else ""
    return (f'<tr><td style="padding:0 0 12px;"><table role="presentation" width="100%" cellspacing="0" cellpadding="0" '
            f'style="background:#ffffff;border-radius:14px;table-layout:fixed;"><tr><td style="padding:22px 20px;">'
            f'<h2 style="{H2}">{title}</h2>{lead}{body}</td></tr></table></td></tr>')


def value_rows(rows):
    return ('<table role="presentation" width="100%" cellspacing="0" cellpadding="0">' + "".join(
        f'<tr><td style="padding:11px 10px 11px 0;border-top:1px solid {LINE};font-size:14px;line-height:1.5;">{escape(label)}<br>'
        f'<span style="{SMALL}">{escape(hint)}</span></td>'
        f'<td align="right" style="padding:11px 0;border-top:1px solid {LINE};font-size:15px;white-space:nowrap;color:{INK};"><b>{value}</b></td></tr>'
        for label, value, hint in rows) + "</table>")


def key_tiles(stats, price):
    """The figures worth a glance as (title, value, unit, hint); both the email and the dashboard show them."""
    tiles = []
    if (value := stats["known"].get(stats["yesterday"])) is not None:
        hours = stats["hours"].get(stats["yesterday"])
        tiles.append((f"Tegnap · {hu_date(stats['yesterday'], weekday=True)}", display_number(value), "kWh",
                      cost_text(value, price) + ("" if not hours else f" · {on_hours(hours)} órán át ment" if on_hours(hours) else " · nem ment a klíma")))
    if stats["forecast"]:
        tiles.append(("Következő 7 nap, várhatóan", f"kb. {display_number(stats['forecast_total'], 1)}", "kWh",
                      f"{cost_text(stats['forecast_total'], price)} · "
                      f"{hu_range(stats['report_date'], stats['forecast'][-1][0])}"))
    if stats["projection"] is not None:
        month = MONTH_NAMES[stats["yesterday"].month - 1].capitalize()
        tiles.append((f"{month} végéig, várhatóan", f"kb. {display_number(stats['projection'], 0)}", "kWh",
                      f"{cost_text(stats['projection'], price)} · eddig {display_number(stats['monthly_total'], 1)} kWh, "
                      f"még {stats['projection_days']} nap"))
    if stats["weekly_on_hours"] is not None:
        previous = stats["weekly_previous_on_hours"]
        tiles.append(("Bekapcsolva az utolsó 7 napban", str(stats["weekly_on_hours"]), "óra", f"{stats['weekly_on_days']}/7 napon"
                      + (f" · előző hét: {previous} óra" if previous is not None else "")))
    if stats["on_average"] is not None:
        tiles.append(("Egy bekapcsolt óra átlaga", display_number(stats["on_average"]), "kWh",
                      f"{cost_text(stats['on_average'], price)} óránként · utolsó 14 nap"))
    if stats["average"] is not None and not price:
        tiles.append(("A kedvezményes keretből", f"{round(stats['average'] / QUOTA_DAILY * 100)}%", "",
                      f"30 napos átlag a háztartás napi {display_number(QUOTA_DAILY)} kWh-s keretéhez mérve"))
    return tiles


def record_rows(stats):
    """(label, value, hint) of the extremes since installation."""
    records, rows = stats["records"], []
    if records["day"]:
        value, day = records["day"]
        rows.append(("Legnagyobb nap", f"{display_number(value)} kWh", hu_date(day, True, True)))
    if records["week"]:
        value, day = records["week"]
        rows.append(("Legnagyobb egymást követő 7 nap", f"{display_number(value)} kWh", hu_range(day, day + timedelta(days=6), True)))
    if records["hour"]:
        value, day, hour = records["hour"]
        rows.append(("Legnagyobb óra az utolsó 14 napban", f"{display_number(value)} kWh", f"{hu_date(day, weekday=True)}, {hour}:00–{hour + 1}:00"))
    if records["streak"]:
        days, last = records["streak"]
        rows.append(("Leghosszabb folyamatos használat", f"{days} nap", f"{hu_range(last - timedelta(days=days - 1), last, True)}, minden nap ment"))
    return rows


def extra_rows(stats, price):
    """(label, value, hint) of the further statistics; a row appears only when its data is complete enough."""
    rows = []
    if stats["earlier_average"]:
        change = percent_change(stats["average"], stats["earlier_average"])
        rows.append(("30 napos átlag változása", f"{signed(change, 0)}%",
                     f"{display_number(stats['average'])} kWh/nap, az azelőtti 30 napban {display_number(stats['earlier_average'])} kWh/nap"))
    if stats["total_average"] is not None:
        rows.append(("Napi átlag a telepítés óta", f"{display_number(stats['total_average'])} kWh",
                     f"{cost_text(stats['total_average'], price)} naponta"))
    if stats["workday_average"] is not None and stats["weekend_average"] is not None:
        rows.append(("Hétköznapi átlag", f"{display_number(stats['workday_average'])} kWh", "hétfőtől péntekig, az utolsó 8 hétből"))
        change = percent_change(stats["weekend_average"], stats["workday_average"])
        rows.append(("Hétvégi átlag", f"{display_number(stats['weekend_average'])} kWh", "szombat és vasárnap"
                     + (f", {signed(change, 0)}% a hétköznapokhoz képest" if change is not None else "")))
    if stats["window_days"] and not price:
        rows.append(("Napok a napi keret felett", f"{stats['over_quota_days']} nap",
                     f"az utolsó 30 napból; ekkor a klíma egymaga többet fogyasztott {display_number(QUOTA_DAILY)} kWh-nál"))
    if stats["daily_on_hours"] is not None:
        rows.append(("Napi működési idő", f"{display_number(stats['daily_on_hours'], 1)} óra", "átlagosan, az utolsó 14 napból"))
        rows.append(("Napi bekapcsolások", display_number(stats["daily_starts"], 1),
                     "átlagosan, az utolsó 14 napból; egy óránál rövidebb szünet nem látszik"))
    if stats["longest_run"]:
        length, day, hour = stats["longest_run"]
        rows.append(("Leghosszabb egyhuzamban", f"{length} óra", f"az utolsó 14 napból; vége: {hu_date(day, weekday=True)}, {hour}:00"))
    if day := stats["coldest_day"]:
        rows.append(("Fogyasztás a leghidegebb napon", f"{display_number(stats['reported'][day])} kWh",
                     f"{hu_date(day, weekday=True)}, átlagosan {display_celsius(stats['temperatures'][day])}; az utolsó 3 hónapból"))
    return rows


def band_rows(stats):
    """(label, days) of the last 30 days by daily consumption."""
    return list(zip(level_labels(DAY_LIMITS, "nem ment", "kWh"), stats["day_bands"])) if stats["window_days"] else []


def daypart_line(stats):
    parts = stats["dayparts"]
    if not parts:
        return ""
    name, share = max(parts, key=lambda part: part[1])
    return f"A legtöbbet {name} fogyaszt: ekkorra esik az utolsó 14 nap fogyasztásának {round(share * 100)}%-a."


def weekday_line(stats):
    averages = [(average, index) for index, (average, _) in enumerate(stats["weekdays"]) if average is not None]
    if len(averages) < 7 or not max(averages)[0]:
        return ""
    return (f"Átlagosan {WEEKDAY_ON[max(averages)[1]]} fogyaszt a legtöbbet ({display_number(max(averages)[0], 1)} kWh), "
            f"{WEEKDAY_ON[min(averages)[1]]} a legkevesebbet ({display_number(min(averages)[0], 1)} kWh).")


def weekly_steps(stats):
    """Last week, what the weather and the usage added, this week: (label, hint, start, end, value text, color)."""
    report_date = stats["report_date"]
    steps = [("Előző 7 nap", f'{hu_range(report_date - timedelta(days=14), report_date - timedelta(days=8))} · '
              f'{stats["weekly_previous_days"]}/7 nap', 0, stats["weekly_previous_total"] or 0,
              f'<b>{display_number(stats["weekly_previous_total"])}</b> kWh', LEVELS[2])]
    if stats["weather_effect"] is not None:
        start = stats["weekly_previous_total"]
        for label, hint, effect in ((weather_cause(stats), "a hőmérséklet változásának hatása", stats["weather_effect"]),
                                    (usage_cause(stats), "bekapcsolt órák, beállított hőfok", stats["usage_effect"])):
            steps.append((label, hint, min(start, start + effect), max(start, start + effect),
                          f'kb. <b>{signed(effect)}</b> kWh', LEVELS[3]))
            start += effect
    steps.append(("Utolsó 7 nap", f'{hu_range(report_date - timedelta(days=7), stats["yesterday"])} · {stats["weekly_days"]}/7 nap', 0,
                  stats["weekly_total"] or 0, f'<b>{display_number(stats["weekly_total"])}</b> kWh', BRAND))
    if stats["expected_week"] is not None:
        expected, margin = stats["expected_week"], stats["expected_margin"]
        steps.append(("Ilyen időben szokásos", f"kb. {display_number(expected, 1)} kWh; a hetek kb. 80%-a ebbe esik",
                      max(Decimal(0), expected - margin), expected + margin,
                      f'{display_number(max(Decimal(0), expected - margin), 1)}–{display_number(expected + margin, 1)} kWh',
                      LEVELS[1]))
    return steps


def missing_text(stats):
    missing = stats["missing"]
    if not missing:
        return ""
    listed = ", ".join(f'{hu_date(day)} ({STATUS_LABELS.get(state, ("Ismeretlen",))[0].lower()})' for day, state in missing[-10:])
    more = f" és további {len(missing) - 10} korábbi nap" if len(missing) > 10 else ""
    return (f'<b>{len(missing)} lezárt naphoz nincs adat:</b> {listed}{more}. '
            'Ezek nem 0 kWh-s napok; kimaradnak a számításokból, ezért az érintett időszakok összege nem teljes.')


def explanations(stats, price):
    return ([("Számítás", STATISTICS_EXPLANATION), ("Ft-becslés", price_explanation(price))]
            + ([("Hónap végi becslés", PROJECTION_EXPLANATION)] if stats["projection"] is not None else [])
            + ([("Bekapcsolt óra", HOURS_EXPLANATION)] if stats["hours"] else [])
            + ([("Időjárás-összevetés", SIGNATURE_EXPLANATION)] if stats["signature"] else [])
            + explained_statuses(stats))


def html_report(stats, total, price, images, workflow_status, trigger, generated_at):
    """images maps each picture to its cid: reference."""
    report_date, yesterday, first_day = stats["report_date"], stats["yesterday"], stats["first_day"]
    week_first = report_date - timedelta(days=7)
    pill_bg, pill_fg = ("#1d4470", "#dbe7f5") if stats["weekly_difference"] is None else ("#dbe7f5", INK)
    status = {"success": "Sikeres", "failure": "Hibás", "cancelled": "Megszakított"}.get(workflow_status, "Ismeretlen")
    run = f"{status}, {TRIGGERS[trigger]}" if trigger in TRIGGERS else status
    since = (f'Telepítés óta ({hu_date(first_day, True)} óta): <b style="color:#ffffff;">{display_number(total)} kWh</b> '
             f'{cost_text(total, price)}' if total is not None else "Telepítés óta ismert fogyasztás: ismeretlen")
    if stats["today_partial"]:
        since += f'<br>Ma eddig (részleges, a nap még tart): {display_number(stats["today_partial"])} kWh'
    outlook = [line for line in (weather_effect_line(stats), weather_verdict(stats)) if line]
    outlook = (f'<div style="margin:14px 0 0;font-size:15px;line-height:1.6;color:#dbe7f5;">'
               f'{"<br>".join(escape(line) for line in outlook)}</div>' if outlook else "")

    def picture(key, alt):
        return (f'<img src="{images[key]}" width="480" alt="{alt}" '
                f'style="display:block;width:100%;max-width:480px;height:auto;margin:6px auto 0;">')

    sections = []
    if total is None:
        sections.append(card("Nincs mérési eredmény", "", "A fogyasztás ismeretlen; nem sikerült mérési eredményt lekérni. "
                                                          "Ez nem jelent 0 kWh-t."))
    if tiles := key_tiles(stats, price):
        sections.append(card("A legfontosabb számok", tile_rows([tile(*content) for content in tiles])))

    steps = weekly_steps(stats)
    weekly_max = max(end for _, _, _, end, _, _ in steps)
    step_rows = bar_rows(
        (label, hint, value, "",
         bar(float(end / weekly_max) if weekly_max else 0, color, 12, max(0.0, float(start / weekly_max)) if weekly_max else 0))
        for label, hint, start, end, value, color in steps)
    climate = "<br>".join(escape(line) for line in weather_lines(stats))
    climate = f'<p style="margin:14px 0 0;font-size:14px;line-height:1.7;color:{TEXT};">{climate}</p>' if climate else ""
    sections.append(card("Heti összehasonlítás",
                         step_rows + climate,
                         f'<b style="color:{INK};">{escape(weekly_trend(stats))}</b>'))

    if stats["forecast"]:
        forecast_max = max(value for *_, value in stats["forecast"])
        forecast_rows = "".join(
            f'<tr><td style="padding:7px 0;font-size:14px;white-space:nowrap;">{hu_date(day, weekday=True)}</td>'
            f'<td align="right" style="padding:7px 10px;font-size:13px;color:{SECONDARY};white-space:nowrap;">{display_celsius(temperature)}</td>'
            f'<td width="40%" style="padding:7px 0;">{bar(float(value / forecast_max) if forecast_max else 0, LEVELS[3], 10)}</td>'
            f'<td align="right" style="padding:7px 0 7px 10px;font-size:14px;white-space:nowrap;"><b>{display_number(value, 1)}</b> kWh</td></tr>'
            for day, temperature, value in stats["forecast"])
        sections.append(card(
            "Előrejelzés · következő 7 nap",
            f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0">{forecast_rows}</table>'
            f'<p style="{MUTED}">{escape(forecast_detail(stats))}. Akkor igaz, ha úgy használod a klímát, mint eddig hasonló időben.</p>',
            f'<b style="color:{INK};">{escape(forecast_summary(stats, price, market=True))}</b>'))

    if images.get("weather"):
        sections.append(card(
            "Mennyit számít az időjárás?",
            picture("weather", "Oszlopdiagram: heti fogyasztás és az adott hét időjárásában szokásos fogyasztás. "
                               "A számok a kép felett és a heti összehasonlításban szerepelnek.")
            + legend_items([("box", LEVELS[2], "heti fogyasztás"), ("box", BRAND, "utolsó 7 nap"),
                            ("line", INK, "ilyen időben szokásos"), ("box", LEVELS[0], "szokásos ingadozás")]
                           + ([("frame", BRAND, "előrejelzés")] if stats["forecast"] else [])
                           + ([("cross", SECONDARY, "hiányos hét")] if any(week[1] is None for week in stats["weather_weeks"]) else []))
            + f'<p style="{MUTED}">Egy oszlop egy hét; minden másodiknál látszik a hét első napja és átlaghőmérséklete. Ha az oszlop teteje a '
              'halvány sávban van, a hét szokásos volt; ha felette, a klíma többet ment, ha alatta, kevesebbet, mint hasonló időben máskor.</p>',
            "<br>".join(escape(line) for line in signature_lines(stats, price))))
    if images.get("hours"):
        profile = ""
        if any(stats["hour_profile"]):
            profile = (f'<p style="margin:20px 0 0;font-size:14px;color:{INK};"><b>Átlagos nap óránként</b> '
                       f'<span style="{SMALL}">legnagyobb óra: {display_number(max(stats["hour_profile"]))} kWh</span></p>'
                       + columns(stats["hour_profile"], [f"{hour}:00" for hour in range(0, 24, 6)], LEVELS[3], 56)
                       + f'<p style="margin:20px 0 0;font-size:14px;color:{INK};"><b>Napszakok aránya</b></p>'
                       + bar_rows((name, "", f"<b>{round(share * 100)}%</b>", "", bar(float(share), LEVELS[3], 10))
                                  for name, share in stats["dayparts"]))
        sections.append(card(
            "Mikor volt bekapcsolva a klíma?",
            picture("hours", "Óránkénti rács: melyik napon melyik órában működött a klíma. "
                             "A bekapcsolt órák szövegesen a napi táblázatban is szerepelnek.")
            + legend_html(level_labels(HOUR_LIMITS, "kikapcsolva", "kWh/óra") + ("nincs adat",)) + profile
            + f'<p style="{MUTED}">Egy négyzet egy óra az utolsó {len(stats["recent"])} lezárt napból, a legfrissebb nap felül. '
              'A bekapcsolt órák száma és a napi fogyasztás a levél alján, a napi táblázatban van.</p>',
            escape(daypart_line(stats))))
    if line := weekday_line(stats):
        averages = [average for average, _ in stats["weekdays"]]
        sections.append(card("A hét napjai", columns(averages, WEEKDAYS, LEVELS[3], 70, [display_number(value, 1) for value in averages])
                             + f'<p style="{MUTED}">Átlagos napi kWh az utolsó 8 hétből.</p>', escape(line)))
    if images.get("calendar"):
        start = calendar_start(stats)
        year = {day: value for day, value in stats["known"].items() if day >= start}
        sections.append(card(
            "Aktivitási naptár · elmúlt 12 hónap",
            picture("calendar", "Naptárrács az elmúlt 12 hónap napi fogyasztásáról, hetenként egy oszlop.")
            + legend_html(level_labels(DAY_LIMITS, "nem ment", "kWh/nap") + ("nincs adat",))
            + f'<p style="{MUTED}">Egy négyzet egy nap, oszloponként egy hét, a régebbi félév felül (ha van adata). Halvány keret: a telepítés előtti nap; '
              'sötétebb keret: hiányzó adat.</p>',
            f'<b>{sum(value >= STANDBY for value in year.values())} napon</b> ment a klíma, összesen '
            f'<b>{display_number(sum(year.values()))} kWh</b> ({hu_range(max(start, first_day), yesterday, True)}).'))

    window = hu_range(stats["window_first"], yesterday) if stats["window_span"] else "nincs lezárt nap"
    if images.get("chart"):
        shown = chart_days(stats)
        weather = " Alul a napi átlaghőmérséklet." if any(day in stats["temperatures"] for day in shown) else ""
        sections.append(card(
            f"Napi fogyasztás · utolsó {len(shown)} nap",
            picture("chart", "Napi fogyasztás oszlopdiagram 7 napos mozgóátlaggal. "
                             "A pontos értékek a táblázatban és a csatolt CSV-ben szerepelnek.")
            + legend_items([("box", LEVELS[2], "napi fogyasztás"), ("box", BRAND, "utolsó 7 nap"), ("line", INK, "7 napos átlag")]
                           + ([("dash", SECONDARY, "30 napos átlag")] if stats["average"] is not None else [])
                           + ([("cross", SECONDARY, "hiányzó adat")] if any(day not in stats["known"] for day in shown) else []))
            + f'<p style="{MUTED}">A szám a legnagyobb napot jelöli.{weather}</p>'))
    usage = (f'Az utolsó 30 napból <b>{stats["active_days"]}</b> napon ment a klíma, <b>{stats["zero_days"]}</b> napon nem.'
             if stats["window_days"] else "")
    sections.append(card("Napi értékek · utolsó 30 nap", tile_rows([
        tile("Napi átlag", display_number(stats["average"]), "kWh", cost_text(stats["average"], price) + " naponta"
             if stats["average"] is not None else "Nincs jelentett nap"),
        tile("Napi medián", display_number(stats["median"]), "kWh", "A napok fele ennél kevesebbet fogyasztott"),
        tile("Legnagyobb nap", display_number(stats["peak"]), "kWh",
             hu_date(stats["peak_date"], weekday=True) if stats["peak_date"] else "Nincs jelentett nap"),
        tile("Legkisebb használati nap", display_number(stats["minimum"]), "kWh",
             hu_date(stats["minimum_date"], weekday=True) if stats["minimum_date"] else "Egyik napon sem ment a klíma")])
        + f'<p style="{MUTED}">{window} · {stats["window_days"]}/{stats["window_span"]} nap jelentett adattal</p>', usage))
    if bands := band_rows(stats):
        sections.append(card("Napok megoszlása · utolsó 30 nap", bar_rows(
            (label if index == 0 else f"{label} kWh".replace(" kWh kWh", " kWh"), "", f"<b>{count}</b> nap", "",
             bar(count / stats["window_days"], LEVELS[index], 10)) for index, (label, count) in enumerate(bands)),
            "Hány napon mennyit fogyasztott a klíma."))
    if extra := extra_rows(stats, price):
        sections.append(card("További statisztikák", value_rows(extra)))

    current_label, previous_label, comparison = month_labels(stats)
    month_tiles = tile_rows([
        tile(current_label, display_number(stats["monthly_total"]), "kWh",
             f'{hu_range(stats["month_first"], yesterday) if stats["monthly_span"] else "—"} · '
             f'{stats["monthly_days"]}/{stats["monthly_span"]} nap · {cost_text(stats["monthly_total"], price) or "—"}'),
        tile(previous_label, display_number(stats["previous_month_total"]), "kWh",
             f'{stats["previous_month_days"]}/{stats["previous_month_span"]} nap adata · '
             f'{cost_text(stats["previous_month_total"], price) or "—"}')])
    month_max = max((month["total"] for month in stats["months"] if month["total"] is not None), default=0)
    month_rows = bar_rows(
        (f'{month["month"].year}. {MONTH_NAMES[month["month"].month - 1]}', f'{display_number(month["average"])} kWh/nap',
         f'<b>{display_number(month["total"])}</b> kWh', cost_text(month["total"], price),
         bar(float(month["total"] / month_max) if month["total"] and month_max else 0, BRAND if month["complete"] else LEVELS[2], 12))
        for month in stats["months"])
    compared = f'<p style="margin:12px 0 0;font-size:14px;line-height:1.6;">{escape(comparison)}</p>' if comparison else ""
    monthly = (f'{month_rows}<p style="{MUTED}">Világosabb sáv: nem teljes hónap. A kWh/nap érték ezeket is összehasonlíthatóvá teszi.</p>'
               if stats["months"] else "")
    sections.append(card("Havi fogyasztás", month_tiles + compared + monthly))
    if records := record_rows(stats):
        sections.append(card("Rekordok a telepítés óta", value_rows(records)))

    table_max = max((stats["known"][day] for day in stats["recent"] if day in stats["known"]), default=0)
    table_rows = []
    for day in stats["recent"]:
        value = stats["known"].get(day)
        label, color, background = STATUS_LABELS.get(stats["statuses"].get(day), ("Ismeretlen", SECONDARY, "#eef2f7"))
        badge = ("" if stats["statuses"].get(day) == "reported" else
                 f'<span style="padding:3px 6px;border-radius:4px;background:{background};color:{color};font-size:12px;">{label}</span>')
        hours = stats["hours"].get(day)
        running_hours = "" if hours is None else (
            f'<div style="margin-top:6px;font-size:13px;line-height:1.6;"><b>{on_hours(hours)} óra</b> · '
            f'{", ".join(f"""<span style="white-space:nowrap;">{part}</span>""" for part in on_ranges(hours).replace(":00", "").split(", "))}'
            f' óra között</div>' if on_hours(hours) else f'<div style="{SMALL}">Egész nap kikapcsolva</div>')
        temperature = (f'<br><span style="{SMALL}">{display_celsius(stats["temperatures"][day])}</span>'
                       if day in stats["temperatures"] else "")
        peak = value is not None and value == table_max and value > 0
        cell = f'padding:9px 5px;border-bottom:1px solid {LINE};vertical-align:top;{"background:#f1f6fc;" if peak else ""}'
        amount = bar(float(value / table_max) if table_max else 0, BRAND, 8) if value and value >= STANDBY else badge
        table_rows.append(
            f'<tr><td style="{cell}white-space:nowrap;">{hu_date(day)} <span style="{SMALL}">'
            f'{WEEKDAYS[day.weekday()]}</span>{temperature}</td>'
            f'<td width="52%" style="{cell}">{amount}{running_hours}</td>'
            f'<td align="right" style="{cell}white-space:nowrap;"><b>{display_number(value)}</b></td></tr>')
    table_body = "".join(table_rows) or '<tr><td colspan="3" style="padding:12px;">Nincs elérhető napi adat.</td></tr>'
    head = f"padding:8px 4px;border-bottom:2px solid {LINE};"
    quality = missing_text(stats)
    quality = (f'<div style="margin:16px 0 0;padding:14px 16px;background:{SURFACE};border-left:4px solid #94a3b8;'
               f'font-size:13px;line-height:1.7;color:{TEXT};">{quality}</div>' if quality else "")
    sections.append(card(
        "Legutóbbi 14 nap",
        f'<table width="100%" cellspacing="0" cellpadding="0" style="font-size:14px;"><thead><tr style="color:{SECONDARY};font-size:13px;">'
        f'<th scope="col" align="left" style="{head}">Nap</th><th scope="col" align="left" style="{head}">Mikor ment a klíma?</th>'
        f'<th scope="col" align="right" style="{head}">kWh</th></tr></thead><tbody>'
        f'{table_body}</tbody></table>{quality}',
        "A kiemelt sor a legnagyobb nap. A teljes időszak a CSV-mellékletben található."))
    sections.append(card("Hogyan olvasd a riportot?", "".join(
        f'<p style="margin:10px 0;font-size:13px;color:{SECONDARY};line-height:1.65;"><b style="color:{INK};">{escape(label)}:</b> {escape(text)}</p>'
        for label, text in explanations(stats, price))))
    weather_credit = " Időjárási adat: Open-Meteo.com (CC BY 4.0)." if stats["temperatures"] else ""
    return keep_together(f'''<!DOCTYPE html><html lang="hu"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body style="margin:0;-webkit-text-size-adjust:100%;background:#e9eef5;font-family:Arial,Helvetica,sans-serif;color:{TEXT};">
<div style="display:none;max-height:0;overflow:hidden;">Utolsó 7 nap: {display_number(stats['weekly_total'])} kWh {cost_text(stats['weekly_total'], price)} · {escape(weather_verdict(stats) or weekly_headline(stats))}</div>
<table role="presentation" width="100%" cellspacing="0" cellpadding="0"><tr><td align="center" style="padding:20px 8px;">
<table role="presentation" width="640" cellspacing="0" cellpadding="0" style="width:100%;max-width:640px;table-layout:fixed;">
<tr><td style="padding:0 0 12px;"><table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#ffffff;border-radius:14px;"><tr>
<td style="padding:16px 20px;"><img src="{images['logo']}" width="100" height="26" alt="AUX" style="display:block;width:100px;height:26px;"></td>
<td align="right" style="padding:16px 20px;{SMALL}">AURA · ENERGIARIPORT<br>{hu_date(generated_at.date(), True)} {generated_at:%H:%M}</td></tr></table></td></tr>
<tr><td style="padding:0 0 12px;"><table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:{INK};border-radius:14px;"><tr><td style="padding:26px 22px;color:#ffffff;">
<h1 style="margin:0;font-size:15px;line-height:1.5;">Klíma energiafogyasztás</h1>
<div style="font-size:14px;color:#c9d9ec;line-height:1.6;">Utolsó 7 lezárt nap · {hu_range(week_first, yesterday)}</div>
<div style="margin:10px 0 0;font-size:46px;line-height:1.2;"><b>{display_number(stats['weekly_total'])}</b> <span style="font-size:20px;color:#c9d9ec;">kWh</span></div>
<div style="margin:6px 0 0;font-size:16px;line-height:1.5;">{cost_text(stats['weekly_total'], price, market=True)}</div>
<div style="margin:14px 0 0;"><span style="display:inline-block;padding:6px 10px;border-radius:6px;background:{pill_bg};color:{pill_fg};font-size:14px;font-weight:bold;line-height:1.4;">{escape(weekly_headline(stats))}</span></div>{outlook}
<div style="margin:16px 0 0;padding-top:12px;border-top:1px solid #23466e;font-size:14px;color:#c9d9ec;line-height:1.7;">{since}<br><span style="font-size:12px;color:#c9d9ec;">{escape(price_note(price))}</span></div></td></tr></table></td></tr>
{''.join(sections)}
<tr><td style="padding:6px 20px 12px;{SMALL}">
{escape(price_note(price))}<br>
Adatlefedettség: {display_number(stats['coverage'])}% ({stats['known_days']}/{stats['closed_days']} lezárt nap) · Futás: {escape(run)}<br>
Képek nélkül is olvashatók a számok; a teljes napi adatsort a CSV-melléklet őrzi.{weather_credit}</td></tr>
</table></td></tr></table></body></html>''')


def plain_report(rows, stats, total, price, summary, workflow_status, trigger, generated_at):
    report_date, yesterday = stats["report_date"], stats["yesterday"]
    status = {"success": "Sikeres", "failure": "Hibás", "cancelled": "Megszakított"}.get(workflow_status, "Ismeretlen")
    lines = ["AUX klíma — energiariport", f"Generálva: {hu_date(generated_at.date(), True)} {generated_at:%H:%M %Z}", "",
             f"Utolsó 7 lezárt nap ({hu_range(report_date - timedelta(days=7), yesterday)}): "
             f"{display_number(stats['weekly_total'])} kWh ({stats['weekly_days']}/7 nap) {cost_text(stats['weekly_total'], price, market=True)}".rstrip(),
             price_note(price),
             f"Előző 7 nap ({hu_range(report_date - timedelta(days=14), report_date - timedelta(days=8))}): "
             f"{display_number(stats['weekly_previous_total'])} kWh ({stats['weekly_previous_days']}/7 nap)",
             "Heti fogyasztási trend: " + weekly_trend(stats)]
    lines.extend(line for line in (weather_effect_line(stats), *weather_lines(stats)) if line)
    if stats["forecast"]:
        lines.extend(["", forecast_summary(stats, price, market=True), forecast_detail(stats)])
        lines.extend(f"{hu_date(day, weekday=True)}: {display_celsius(temperature)} → kb. {display_number(value, 1)} kWh"
                     for day, temperature, value in stats["forecast"])
    if stats["signature"]:
        lines.extend(["", "Mennyit számít az időjárás?", *signature_lines(stats, price), ""])
    tiles = key_tiles(stats, price)
    if tiles:
        lines.extend(["", "A legfontosabb számok:", *(f"{title}: {value} {unit}".rstrip() + f" ({hint})" for title, value, unit, hint in tiles), ""])
    lines.append(f"Telepítés óta ({hu_date(stats['first_day'], True)} óta): {display_number(total)} kWh {cost_text(total, price)}".rstrip()
                 if total is not None else "A fogyasztás ismeretlen; ez nem jelent 0 kWh-t.")
    if stats["today_partial"]:
        lines.append(f"Ma eddig (részleges, a nap még tart): {display_number(stats['today_partial'])} kWh")
    if stats["hours"]:
        if stats["weekly_on_hours"] is not None:
            lines.append(f"Bekapcsolva az utolsó 7 napban: {stats['weekly_on_days']}/7 napon, összesen {stats['weekly_on_hours']} órán át")
        lines.extend(["", "Mikor volt bekapcsolva a klíma?"])
        lines.extend(f"{hu_date(day, weekday=True)}: " + (
            "nincs óránkénti adat" if (hours := stats["hours"].get(day)) is None else
            f"{on_ranges(hours)} ({on_hours(hours)} óra)" if on_hours(hours) else "egész nap kikapcsolva")
            for day in stats["recent"])
    lines.extend(line for line in (daypart_line(stats), weekday_line(stats)) if line)
    window = hu_range(stats["window_first"], yesterday) if stats["window_span"] else "nincs lezárt nap"
    lines.extend(["", f"Utolsó 30 nap ({window}), {stats['window_days']}/{stats['window_span']} nap jelentett adattal:",
                  f"Napi átlag: {display_number(stats['average'])} kWh",
                  f"Napi medián: {display_number(stats['median'])} kWh",
                  f"Legnagyobb napi érték: {display_number(stats['peak'])} kWh "
                  f"({hu_date(stats['peak_date'], weekday=True) if stats['peak_date'] else 'nincs adat'})",
                  f"Legkisebb használati nap: {display_number(stats['minimum'])} kWh "
                  f"({hu_date(stats['minimum_date'], weekday=True) if stats['minimum_date'] else 'nincs adat'})",
                  f"{stats['active_days']} napon ment a klíma, {stats['zero_days']} napon nem.", ""])
    current_label, previous_label, comparison = month_labels(stats)
    lines.append(f"{current_label}: {display_number(stats['monthly_total'])} kWh "
                 f"({stats['monthly_days']}/{stats['monthly_span']} nap adata) {cost_text(stats['monthly_total'], price)}".rstrip())
    if comparison:
        lines.append(comparison)
    lines.append(f"{previous_label}: {display_number(stats['previous_month_total'])} kWh "
                 f"({stats['previous_month_days']}/{stats['previous_month_span']} nap adata) "
                 f"{cost_text(stats['previous_month_total'], price)}".rstrip())
    if stats["months"]:
        lines.extend(["", "Havi összesítés:"])
        lines.extend(f"{month['month'].year}. {MONTH_NAMES[month['month'].month - 1]}: {display_number(month['total'])} kWh "
                     f"({month['days']}/{month['span']} nap, {display_number(month['average'])} kWh/nap)"
                     for month in stats["months"])
    if bands := band_rows(stats):
        lines.extend(["", "Napok megoszlása az utolsó 30 napból (kWh/nap):", *(f"{label}: {count} nap" for label, count in bands)])
    if extra := extra_rows(stats, price):
        lines.extend(["", "További statisztikák:", *(f"{label}: {value} ({hint})" for label, value, hint in extra)])
    if records := record_rows(stats):
        lines.extend(["", "Rekordok a telepítés óta:", *(f"{label}: {value} ({hint})" for label, value, hint in records)])
    lines.append("")
    if stats["missing"]:
        lines.append("Hiányzó napok (nem 0 kWh): " + ", ".join(
            f"{hu_date(day, True)} ({STATUS_LABELS.get(state, ('Ismeretlen',))[0].lower()})" for day, state in stats["missing"]))
    lines.extend([f"Adatlefedettség: {display_number(stats['coverage'])}% ({stats['known_days']}/{stats['closed_days']} lezárt nap)",
                  "", "Hogyan olvasd a riportot?", *(f"{label}: {text}" for label, text in explanations(stats, price))])
    if stats["temperatures"]:
        lines.append("Időjárási adat: Open-Meteo.com (CC BY 4.0).")
    lines.extend(["", f"Futás állapota: {status}{', ' + TRIGGERS[trigger] if trigger in TRIGGERS else ''}",
                  f"Lekérdezés eredménye: {summary.get('outcome', 'nem készült összegzés')}"])
    if rows:
        lines.extend(["", "Napi bontás:"])
        for row in rows:
            day, value = date.fromisoformat(row["date"]), measurement(row)
            state = "" if row.get("status") == "reported" else \
                f" ({STATUS_LABELS.get(row.get('status'), ('Ismeretlen',))[0].lower()})"
            lines.append(f"{hu_date(day, True, True)}: {display_number(value) + ' kWh' if value is not None else 'ismeretlen'}{state}")
    return "\n".join(lines) + "\n"


def read_hourly(path):
    hourly = {}
    if path and path.exists():
        with path.open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream, delimiter=";"):
                hourly.setdefault(date.fromisoformat(row["date"]), [None] * 24)[int(row["hour"])] = measurement(row)
    return hourly


def load_report(output, location=None, weather=None):
    candidates = sorted(Path(output).glob("*/summary.json"))
    summary_path = candidates[-1] if candidates else None
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path else {}
    daily = summary.get("daily", {})
    csv_path = summary_path.parent / "energy_daily.csv" if summary_path else None
    rows = []
    if csv_path and csv_path.exists():
        with csv_path.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream, delimiter=";"))
    total = Decimal(daily["known_consumption_kwh"]) if daily.get("known_consumption_kwh") is not None else None
    timezone = summary.get("local_timezone", "Europe/Budapest")
    generated_at = datetime.now(ZoneInfo(timezone))
    report_date = generated_at.date()
    temperatures = ((weather or daily_temperatures)(*location, report_date - timedelta(days=SIGNATURE_WINDOW),
                                                    report_date + timedelta(days=FORECAST_DAYS - 1), timezone)
                    if location and rows else {})
    hourly = read_hourly(summary_path.parent / "energy_hourly.csv" if summary_path else None)
    stats = daily_statistics(rows, report_date, temperatures, hourly)
    return rows, summary, csv_path, total, stats, generated_at


RENDERERS = {"weather": (weather_png, "weather_weeks.png"), "hours": (hours_png, "hourly_activity.png"),
             "calendar": (calendar_png, "activity_calendar.png"), "chart": (chart_png, "daily_consumption.png")}


def report_images(stats):
    """The pictures this report has data for, in RENDERERS order."""
    shown = {"weather": bool(stats["weather_weeks"]), "hours": bool(stats["hours"]), "calendar": bool(stats["known"]),
             "chart": any(day in stats["known"] for day in chart_days(stats))}
    return [key for key in RENDERERS if shown[key]]


def build_message(output, sender, recipient, workflow_status="unknown", trigger="", price=None, location=None):
    message = EmailMessage()
    message["From"] = sender
    message["To"] = recipient
    message["Date"] = formatdate(localtime=False)
    message["Message-ID"] = make_msgid()
    rows, summary, csv_path, total, stats, generated_at = load_report(output, location)
    report_date = generated_at.date()
    badge = change_badge(stats["weekly_change"]) if stats["weekly_difference"] is not None else ""
    week = hu_range(report_date - timedelta(days=7), stats["yesterday"])
    headline = (f"{week}: {display_number(stats['weekly_total'])} kWh{f' ({badge})' if badge else ''}"
                if stats["weekly_total"] is not None else f"{week}: nincs mérési adat")
    message["Subject"] = (f"AUX Aura energiariport • {headline} • összesen: {display_number(total)} kWh" if total is not None
                          else f"AUX Aura energiariport • {headline} • összesen: ismeretlen (nincs mérési eredmény)")
    message.set_content(plain_report(rows, stats, total, price, summary, workflow_status, trigger, generated_at))
    images = {key: make_msgid(domain="aux-stat.local")[1:-1] for key in ["logo", *report_images(stats)]}
    message.add_alternative(html_report(stats, total, price, {key: f"cid:{cid}" for key, cid in images.items()},
                                        workflow_status, trigger, generated_at), subtype="html")
    html_part = message.get_payload()[-1]
    html_part.add_related((Path(__file__).parent / "assets" / "aux-logo.png").read_bytes(),
                          maintype="image", subtype="png", cid=f"<{images['logo']}>",
                          disposition="inline", filename="aux-logo.png")
    for key, (render, filename) in RENDERERS.items():
        if key in images:
            html_part.add_related(render(stats), maintype="image", subtype="png",
                                  cid=f"<{images[key]}>", disposition="inline", filename=filename)
    if csv_path and csv_path.exists():
        message.add_attachment(csv_path.read_bytes(), maintype="text", subtype="csv", filename="energy_daily.csv")
    return message


def send_message(message, host, port, username, password):
    context = ssl.create_default_context()
    if port == 465:
        connection = smtplib.SMTP_SSL(host, port, timeout=30, context=context)
    elif port == 587:
        connection = smtplib.SMTP(host, port, timeout=30)
    else:
        raise ValueError("SMTP_PORT csak 465 (TLS) vagy 587 (STARTTLS) lehet.")
    with connection as server:
        if port == 587:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
        server.login(username, password)
        refused = server.send_message(message)
        if refused:
            raise ValueError("Az SMTP-szerver nem fogadta el minden címzett címét.")


def report_settings(environment):
    price = location = None
    if environment.get("ENERGY_PRICE_HUF_PER_KWH"):
        try:
            price = Decimal(environment["ENERGY_PRICE_HUF_PER_KWH"].strip().replace(",", "."))
        except InvalidOperation:
            pass
        if price is None or not price.is_finite() or price <= 0:
            print("Érvénytelen ENERGY_PRICE_HUF_PER_KWH; a riport az alapértelmezett árakkal készül.", file=sys.stderr)
            price = None
    if environment.get("WEATHER_LATITUDE") and environment.get("WEATHER_LONGITUDE"):
        try:
            location = (float(environment["WEATHER_LATITUDE"].replace(",", ".")),
                        float(environment["WEATHER_LONGITUDE"].replace(",", ".")))
        except ValueError:
            print("Érvénytelen WEATHER_LATITUDE / WEATHER_LONGITUDE; a riport hőmérséklet nélkül készül.", file=sys.stderr)
    return price, location


def main(argv=None):
    parser = argparse.ArgumentParser(description="AUX fogyasztási riport küldése e-mailben")
    parser.add_argument("--output", type=Path, default=Path("output"))
    args = parser.parse_args(argv)
    required = ("EMAIL_TO", "EMAIL_FROM", "SMTP_HOST", "SMTP_USERNAME", "SMTP_PASSWORD")
    missing = [key for key in required if not os.environ.get(key)]
    if missing:
        print("Hiányzó e-mail-beállítások: " + ", ".join(missing), file=sys.stderr)
        return 1
    price, location = report_settings(os.environ)
    try:
        message = build_message(args.output, os.environ["EMAIL_FROM"], os.environ["EMAIL_TO"],
                                os.environ.get("WORKFLOW_STATUS", "unknown"), os.environ.get("GITHUB_EVENT_NAME", ""),
                                price, location)
        send_message(message, os.environ["SMTP_HOST"], int(os.environ.get("SMTP_PORT") or "587"),
                     os.environ["SMTP_USERNAME"], os.environ["SMTP_PASSWORD"])
    except (OSError, ValueError, smtplib.SMTPException):
        # SMTP replies can echo account details; never copy them into CI logs.
        print("Az e-mail küldése sikertelen. Ellenőrizd az SMTP-beállításokat és a szolgáltatói hozzáférést.", file=sys.stderr)
        return 1
    print("A fogyasztási riport e-mailben elküldve.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
