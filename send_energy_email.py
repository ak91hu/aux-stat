"""Send the AUX daily CSV and a Hungarian summary using authenticated TLS SMTP."""
from __future__ import annotations

import argparse
import csv
import json
import io
import math
import os
import smtplib
import ssl
import sys
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from decimal import Decimal, InvalidOperation
from datetime import datetime, timedelta
from html import escape
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo


STATUS_EXPLANATIONS = (
    ("Jelentett", "Egy már elmúlt naphoz a felhőből kapott fogyasztási érték. "
     "A riport lezárt napként kezeli; az érték napi összesítésből vagy az elérhető óránkénti adatok összegéből származik."),
    ("Részleges", "A lekérdezés napja még nem ért véget. Az érték csak a már lezárt órákhoz "
     "elérhető fogyasztást tartalmazza, ezért a nap végéig még nőhet. Ez önmagában nem hiba."),
    ("Nincs adat", "A felhő nem adott kiolvasható fogyasztási értéket az adott napra. "
     "Ez nem jelent 0 kWh-t; az ilyen nap kimarad a számításokból."),
    ("Lekérdezési hiba", "Az adat lekérése sikertelen volt, ezért a napi fogyasztás ismeretlen. "
     "Ez a nap is kimarad a számításokból."),
)
STATISTICS_EXPLANATION = (
    "Az ismert fogyasztás összege a jelentett és a részleges napokat is tartalmazza. "
    "Az átlag, a medián, a minimum és a maximum csak a lezárt, jelentett napokból készül, "
    "hogy a még befejezetlen nap ne torzítsa az összehasonlítást. "
    "A jelentett 0 kWh valódi adatként beleszámít."
)


def measurement(row):
    try:
        value = Decimal(row.get("consumption_kwh", ""))
        return value if value.is_finite() and value >= 0 else None
    except InvalidOperation:
        return None


def display_number(value):
    return f"{Decimal(str(value)):.2f}".replace(".", ",") if value is not None else "—"


def daily_statistics(rows, report_date):
    known = [(row, value) for row in rows
             if row.get("status") in ("reported", "partial") and (value := measurement(row)) is not None]
    complete = [(row, value) for row, value in known if row.get("status") == "reported"]
    values = [value for _, value in complete]
    low = min(complete, key=lambda item: item[1]) if complete else None
    peak = max(complete, key=lambda item: item[1]) if complete else None
    last_week = [(row, value) for row, value in complete
                 if (report_date - timedelta(days=7)).isoformat() <= row.get("date", "") < report_date.isoformat()]
    previous_week = [(row, value) for row, value in complete
                     if (report_date - timedelta(days=14)).isoformat() <= row.get("date", "")
                     < (report_date - timedelta(days=7)).isoformat()]
    month = [(row, value) for row, value in known
             if report_date.replace(day=1).isoformat() <= row.get("date", "") <= report_date.isoformat()]
    weekly_total = sum((value for _, value in last_week), Decimal(0)) if last_week else None
    previous_total = sum((value for _, value in previous_week), Decimal(0)) if previous_week else None
    # Compare only two fully measured weeks; missing days must not look like savings.
    comparable = (len({row["date"] for row, _ in last_week}) == 7
                  and len({row["date"] for row, _ in previous_week}) == 7)
    return {
        "average": sum(values) / len(values) if values else None,
        "median": median(values) if values else None,
        "minimum": low[1] if low else None, "minimum_date": low[0].get("date", "") if low else "",
        "peak": peak[1] if peak else None, "peak_date": peak[0].get("date", "") if peak else "",
        "complete_days": len(complete), "partial_days": len(known) - len(complete),
        "missing_days": len(rows) - len(known), "days_with_data": len(known),
        "coverage": Decimal(len(known) * 100) / len(rows) if rows else None,
        "active_days": sum(value > 0 for value in values), "zero_days": values.count(0),
        "weekly_total": weekly_total, "weekly_days": len(last_week),
        "weekly_previous_total": previous_total, "weekly_previous_days": len(previous_week),
        "weekly_difference": weekly_total - previous_total if comparable else None,
        "weekly_change": (weekly_total - previous_total) / previous_total * 100
                         if comparable and previous_total > 0 else None,
        "monthly_total": sum((value for _, value in month), Decimal(0)) if month else None,
        "monthly_days": len(month), "monthly_partial_days": sum(row["status"] == "partial" for row, _ in month),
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


def chart_png(rows):
    """Render locally: the email never needs a public chart URL or external service."""
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.patches import Patch
    from matplotlib.lines import Line2D

    visible = rows[-31:]
    figure = Figure(figsize=(9, 3.6), dpi=140, facecolor="white")
    FigureCanvasAgg(figure)
    axis = figure.subplots()
    for index, row in enumerate(visible):
        value = measurement(row)
        if value is None:
            axis.plot(index, 0, marker="x", color="#94a3b8", markersize=7, clip_on=False)
        else:
            color = "#c47b20" if row.get("status") == "partial" else "#004d9f"
            axis.bar(index, float(value), width=0.65, color=color, zorder=3)
            if value == 0:
                axis.plot(index, 0, marker="o", color=color, markersize=4, clip_on=False)
    axis.set_ylabel("Fogyasztás (kWh)", color="#475569")
    step = max(1, math.ceil(len(visible) / 12))
    ticks = list(range(0, len(visible), step))
    if visible and len(visible) - 1 not in ticks:
        ticks.append(len(visible) - 1)
    axis.set_xticks(ticks, [visible[i]["date"][5:].replace("-", ".") for i in ticks], rotation=35, ha="right")
    axis.set_xlim(-0.7, max(0.7, len(visible) - 0.3))
    axis.set_ylim(bottom=0)
    axis.grid(axis="y", color="#e2e8f0", zorder=0)
    axis.set_axisbelow(True)
    for side in ("top", "right"):
        axis.spines[side].set_visible(False)
    for side in ("bottom", "left"):
        axis.spines[side].set_color("#cbd5e1")
    axis.tick_params(colors="#475569", labelsize=9)
    axis.legend(handles=[Patch(color="#004d9f", label="Jelentett napi adat"),
                         Patch(color="#c47b20", label="Részleges nap"),
                         Line2D([], [], marker="x", linestyle="none", color="#94a3b8", label="Hiányzó adat (nem 0)")],
                loc="upper center", bbox_to_anchor=(0.5, 1.2), ncol=3, frameon=False, fontsize=8)
    figure.tight_layout()
    stream = io.BytesIO()
    figure.savefig(stream, format="png", facecolor="white")
    return stream.getvalue()


def html_report(rows, total, stats, chart_id, logo_id, workflow_status, generated_at):
    period = f"{rows[0]['date']} – {rows[-1]['date']}" if rows else "Nem áll rendelkezésre napi adatsor"
    metrics = (("Napi átlag", stats["average"], "Lezárt, jelentett napok"),
               ("Napi medián", stats["median"], "A napi értékek középértéke"),
               ("Legnagyobb napi érték", stats["peak"], stats["peak_date"] or "Nincs lezárt napi adat"),
               ("Legkisebb napi érték", stats["minimum"], stats["minimum_date"] or "Nincs lezárt napi adat"),
               ("Utolsó 7 lezárt nap", stats["weekly_total"], f'{stats["weekly_days"]}/7 naphoz van jelentett adat'),
               ("Aktuális hónap eddig", stats["monthly_total"],
                f'{stats["monthly_days"]} nap adata, ebből {stats["monthly_partial_days"]} részleges'))
    metric_cells = [
        f'<td width="50%" valign="top" style="padding:16px 12px;border:1px solid #dce5f0;'
        f'border-radius:10px;background:#f7faff;">'
        f'<div style="font-size:12px;color:#475569;line-height:1.5;">{title}</div>'
        f'<div style="margin-top:8px;font-size:26px;color:#123255;line-height:1.3;">'
        f'<b>{display_number(value)}</b> <span style="font-size:12px;">kWh</span></div>'
        f'<div style="margin-top:6px;font-size:11px;color:#475569;line-height:1.5;">{escape(hint)}</div></td>'
        for title, value, hint in metrics]
    statistics_rows = "".join(f'<tr>{"".join(metric_cells[index:index + 2])}</tr>'
                              for index in range(0, len(metric_cells), 2))
    labels = {"reported": ("Jelentett", "#004d9f", "#edf5ff"),
              "partial": ("Részleges", "#885319", "#fff4e2"),
              "no_data": ("Nincs adat", "#475569", "#f1f5f9"),
              "query_error": ("Lekérdezési hiba", "#a32929", "#fff1f1")}
    table_rows = []
    for row in reversed(rows[-14:]):
        label, color, background = labels.get(row.get("status"), ("Ismeretlen", "#475569", "#f1f5f9"))
        table_rows.append(f'<tr>'
                          f'<td style="padding:12px 4px;border-bottom:1px solid #e2e8f0;">{escape(row["date"])}</td>'
                          f'<td align="right" style="padding:12px 4px;border-bottom:1px solid #e2e8f0;">'
                          f'<b>{display_number(measurement(row))}</b></td>'
                          f'<td style="padding:12px 4px;border-bottom:1px solid #e2e8f0;">'
                          f'<span style="padding:4px 6px;border-radius:4px;background:{background};color:{color};'
                          f'font-size:11px;">{label}</span></td></tr>')
    notes = ""
    if total is None:
        notes = '<p style="padding:14px;background:#fff4e2;color:#885319;line-height:1.6;">A fogyasztás ismeretlen; nem sikerült mérési eredményt lekérni. Ez nem jelent 0 kWh-t.</p>'
    explanations = "".join(
        f'<p style="margin:8px 0;font-size:12px;color:#475569;line-height:1.6;">'
        f'<b style="color:#123255;">{escape(label)}:</b> {escape(description)}</p>'
        for label, description in STATUS_EXPLANATIONS)
    status = {"success": "Sikeres", "failure": "Hibás", "cancelled": "Megszakított"}.get(workflow_status, "Ismeretlen")
    graph = (f'<h2 style="font-size:20px;margin:28px 0 8px;">Napi fogyasztás</h2>'
             f'<p style="font-size:12px;color:#475569;">{escape(rows[-31:][0]["date"])} – {escape(rows[-1]["date"])}'
             f'{" · a legutóbbi 31 nap" if len(rows) > 31 else ""}</p>'
             f'<img src="cid:{chart_id}" width="600" alt="Napi fogyasztás oszlopdiagram; a részleges napok narancssárgák. A pontos értékek a táblázatban és a csatolt CSV-ben szerepelnek." '
             f'style="display:block;width:100%;max-width:600px;height:auto;">') if chart_id else ""
    difference = stats["weekly_difference"]
    trend_color = "#166534" if difference is not None and difference < 0 else "#885319" if difference else "#004d9f"
    return f'''<!DOCTYPE html><html lang="hu"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body style="margin:0;background:#eef3f9;font-family:Arial,Helvetica,sans-serif;color:#123255;">
<div style="display:none;max-height:0;overflow:hidden;">Ismert fogyasztás: {display_number(total)} kWh · Napi átlag: {display_number(stats['average'])} kWh · Adatlefedettség: {display_number(stats['coverage'])}%</div>
<table role="presentation" width="100%" cellspacing="0" cellpadding="0"><tr><td align="center" style="padding:24px 8px;">
<table role="presentation" width="640" cellspacing="0" cellpadding="0" style="width:100%;max-width:640px;table-layout:fixed;background:#ffffff;border-radius:16px;">
<tr><td style="padding:24px 20px;border-top:4px solid #004d9f;">
<table role="presentation" width="100%" cellspacing="0" cellpadding="0"><tr><td><img src="cid:{logo_id}" width="115" height="30" alt="AUX" style="display:block;width:115px;height:30px;"></td>
<td align="right" style="font-size:11px;color:#475569;line-height:1.7;">AURA · ENERGIARIPORT<br>{generated_at:%Y.%m.%d. %H:%M %Z}</td></tr></table></td></tr>
<tr><td style="padding:24px 20px;background:#123255;color:#ffffff;">
<h1 style="margin:0 0 12px;font-size:24px;line-height:1.3;">Klíma energiafogyasztás</h1>
<div style="font-size:12px;color:#d1e2fa;line-height:1.7;">{escape(period)}<br>Ismert fogyasztás a teljes mérési időszakban</div>
<div style="margin:14px 0 0;font-size:38px;line-height:1.3;"><b>{display_number(total)}</b> <span style="font-size:18px;color:#d1e2fa;">kWh</span></div></td></tr>
<tr><td style="padding:20px 14px;">{notes}
<h2 style="margin:4px 6px 12px;font-size:20px;">Heti fogyasztási trend</h2>
<div style="margin:0 6px 24px;padding:18px 14px;background:#f7faff;border-left:4px solid {trend_color};">
<div style="font-size:22px;font-weight:bold;line-height:1.5;color:{trend_color};">{escape(weekly_trend(stats))}</div>
<p style="margin:12px 0 0;font-size:13px;line-height:1.8;color:#475569;">
Utolsó 7 lezárt nap: <b>{display_number(stats['weekly_total'])} kWh</b> · {stats['weekly_days']}/7 nap<br>
{generated_at.date() - timedelta(days=7):%Y.%m.%d.} – {generated_at.date() - timedelta(days=1):%Y.%m.%d.}<br>
Előző 7 nap: <b>{display_number(stats['weekly_previous_total'])} kWh</b> · {stats['weekly_previous_days']}/7 nap<br>
{generated_at.date() - timedelta(days=14):%Y.%m.%d.} – {generated_at.date() - timedelta(days=8):%Y.%m.%d.}</p>
<p style="margin:12px 0 0;font-size:12px;line-height:1.6;color:#475569;">Az utolsó 7 lezárt naptári nap összehasonlítása az azt megelőző 7 nappal. A mai részleges nap kimarad.</p></div>
<h2 style="margin:4px 6px 12px;font-size:20px;">Fogyasztás számokban</h2>
<table role="presentation" aria-label="Fogyasztási összesítés" width="100%" cellspacing="6" cellpadding="0"><tbody>{statistics_rows}</tbody></table>
<p style="margin:12px 6px;font-size:12px;color:#475569;line-height:1.6;">A heti és havi összeg csak az elérhető méréseket tartalmazza; hiányos adatsornál nem teljes időszaki fogyasztás.</p>
<h2 style="font-size:20px;margin:28px 6px 12px;">Mennyire teljes az adatsor?</h2>
<div style="margin:0 6px;padding:16px;background:#edf5ff;border-left:4px solid #004d9f;font-size:13px;line-height:1.9;">
<b style="font-size:22px;">{display_number(stats['coverage'])}%</b> adatlefedettség · {stats['days_with_data']}/{len(rows)} nap<br>
Lezárt, jelentett: <b>{stats['complete_days']}</b> · Részleges: <b>{stats['partial_days']}</b> · Hiányzó / hibás: <b>{stats['missing_days']}</b><br>
Fogyasztásos lezárt nap: <b>{stats['active_days']}</b> · Nulla fogyasztású lezárt nap: <b>{stats['zero_days']}</b></div>
{graph}<h2 style="font-size:20px;margin:28px 6px 8px;">Legutóbbi napi adatok</h2>
<p style="margin:8px 6px 12px;font-size:12px;color:#475569;line-height:1.6;">A legutóbbi 14 nap, a legfrissebb elöl. A teljes időszak a CSV-mellékletben található, ha készült export.</p>
<table width="100%" cellspacing="0" cellpadding="0" style="font-size:13px;"><thead><tr style="color:#475569;">
<th scope="col" align="left" style="padding:10px 4px;border-bottom:2px solid #dce5f0;">Dátum</th><th scope="col" align="right" style="padding:10px 4px;border-bottom:2px solid #dce5f0;">kWh</th><th scope="col" align="left" style="padding:10px 4px;border-bottom:2px solid #dce5f0;">Adat állapota</th>
</tr></thead><tbody>{''.join(table_rows) or '<tr><td colspan="3" style="padding:12px;">Nincs elérhető napi adat.</td></tr>'}</tbody></table>
<h2 style="font-size:17px;margin:28px 6px 12px;">Hogyan olvasd a riportot?</h2>
<p style="margin:8px 6px;font-size:12px;color:#475569;line-height:1.6;">{STATISTICS_EXPLANATION}</p>
{explanations}</td></tr>
<tr><td style="padding:18px 20px;background:#f7faff;border-top:1px solid #dce5f0;font-size:11px;color:#475569;line-height:1.7;">
Futás állapota: {status} · Időzítés: szerda és vasárnap 00:00 (Europe/Budapest).<br>
Képek nélkül is olvashatók a számok; a teljes napi adatsort a CSV-melléklet őrzi.</td></tr>
</table></td></tr></table></body></html>'''


def build_message(output, sender, recipient, workflow_url="", workflow_status="unknown"):
    message = EmailMessage()
    message["From"] = sender
    message["To"] = recipient
    message["Date"] = formatdate(localtime=False)
    message["Message-ID"] = make_msgid()
    candidates = sorted(Path(output).glob("*/summary.json"))
    summary_path = candidates[-1] if candidates else None
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path else {}
    daily = summary.get("daily", {})
    csv_path = summary_path.parent / "energy_daily.csv" if summary_path else None
    rows = []
    if csv_path and csv_path.exists():
        with csv_path.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream, delimiter=";"))
    total = daily.get("known_consumption_kwh")
    generated_at = datetime.now(ZoneInfo(summary.get("local_timezone", "Europe/Budapest")))
    title = f"AUX Aura energiariport • {generated_at:%Y-%m-%d %H:%M:%S %Z}"
    message["Subject"] = (f"{title} • összesen: {display_number(total)} kWh" if total is not None
                          else f"{title} • összesen: ismeretlen (nincs mérési eredmény)")
    lines = ["AUX klíma — napi fogyasztás", ""]
    if rows:
        lines.append(f"Időszak: {rows[0]['date']} – {rows[-1]['date']}")
    lines.append(f"Rendelkezésre álló fogyasztás összege: {total} kWh" if total is not None
                 else "A fogyasztás ismeretlen; ez nem jelent 0 kWh-t.")
    stats = daily_statistics(rows, generated_at.date())
    lines.extend(["", "Heti fogyasztási trend: " + weekly_trend(stats),
                  f"Utolsó 7 lezárt nap ({generated_at.date() - timedelta(days=7)} – {generated_at.date() - timedelta(days=1)}): "
                  f"{display_number(stats['weekly_total'])} kWh ({stats['weekly_days']}/7 nap)",
                  f"Előző 7 nap ({generated_at.date() - timedelta(days=14)} – {generated_at.date() - timedelta(days=8)}): "
                  f"{display_number(stats['weekly_previous_total'])} kWh ({stats['weekly_previous_days']}/7 nap)", ""])
    lines.extend([f"Napi átlag: {display_number(stats['average'])} kWh",
                  f"Napi medián: {display_number(stats['median'])} kWh",
                  f"Legnagyobb napi érték: {display_number(stats['peak'])} kWh ({stats['peak_date'] or 'nincs adat'})",
                  f"Legkisebb napi érték: {display_number(stats['minimum'])} kWh ({stats['minimum_date'] or 'nincs adat'})",
                  f"Utolsó 7 lezárt nap: {display_number(stats['weekly_total'])} kWh ({stats['weekly_days']}/7 nap adata)",
                  f"Aktuális hónap eddig: {display_number(stats['monthly_total'])} kWh ({stats['monthly_days']} nap adata, ebből {stats['monthly_partial_days']} részleges)",
                  f"Adatlefedettség: {display_number(stats['coverage'])}%",
                  f"Fogyasztásos lezárt napok: {stats['active_days']}; nulla fogyasztású lezárt napok: {stats['zero_days']}",
                  "A heti és havi összeg csak az elérhető méréseket tartalmazza.",
                  STATISTICS_EXPLANATION])
    if daily:
        lines.extend([f"Adattal rendelkező napok (részlegesekkel együtt): {daily.get('days_with_data', '?')}",
                      f"Hiányzó napok: {daily.get('days_without_data', '?')}",
                      f"Ebből részleges napok: {daily.get('partial_days', '?')}"])
    lines.extend(["", "Mit jelentenek az adatállapotok?"])
    lines.extend(f"{label}: {description}" for label, description in STATUS_EXPLANATIONS)
    lines.append("")
    lines.extend([f"Workflow állapota: {workflow_status}",
                  f"Lekérdezés eredménye: {summary.get('outcome', 'nem készült összegzés')}", ""])
    if rows:
        lines.append("Napi bontás (a részleges és hiányzó napok külön jelölve):")
        labels = {"reported": "jelentett", "partial": "részleges", "no_data": "nincs adat", "query_error": "lekérdezési hiba"}
        for row in rows:
            value = f"{row['consumption_kwh']} kWh" if row['consumption_kwh'] else "ismeretlen"
            lines.append(f"{row['date']}: {value} ({labels.get(row['status'], row['status'])})")
    body = "\n".join(lines) + "\n"
    message.set_content(body)
    chart_id = make_msgid(domain="aux-stat.local")[1:-1] if any(measurement(row) is not None for row in rows) else None
    logo_id = make_msgid(domain="aux-stat.local")[1:-1]
    message.add_alternative(html_report(rows, total, stats, chart_id, logo_id, workflow_status, generated_at), subtype="html")
    html_part = message.get_payload()[-1]
    html_part.add_related((Path(__file__).parent / "assets" / "aux-logo.png").read_bytes(),
                          maintype="image", subtype="png", cid=f"<{logo_id}>",
                          disposition="inline", filename="aux-logo.png")
    if chart_id:
        html_part.add_related(chart_png(rows), maintype="image", subtype="png",
                              cid=f"<{chart_id}>", disposition="inline", filename="daily_consumption.png")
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


def main(argv=None):
    parser = argparse.ArgumentParser(description="AUX fogyasztási riport küldése e-mailben")
    parser.add_argument("--output", type=Path, default=Path("output"))
    args = parser.parse_args(argv)
    required = ("EMAIL_TO", "EMAIL_FROM", "SMTP_HOST", "SMTP_USERNAME", "SMTP_PASSWORD")
    missing = [key for key in required if not os.environ.get(key)]
    if missing:
        print("Hiányzó e-mail-beállítások: " + ", ".join(missing), file=sys.stderr)
        return 1
    try:
        message = build_message(args.output, os.environ["EMAIL_FROM"], os.environ["EMAIL_TO"],
                                os.environ.get("WORKFLOW_URL", ""), os.environ.get("WORKFLOW_STATUS", "unknown"))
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
