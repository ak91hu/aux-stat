import contextlib
import io
import json
import re
import tempfile
import unittest
import urllib.error
from pathlib import Path
from email.parser import BytesParser
from email.policy import default
from decimal import Decimal
from datetime import date, datetime, timedelta
from unittest.mock import MagicMock, Mock, patch
from zoneinfo import ZoneInfo

from PIL import Image

import send_energy_email as mail

NBSP = " "


def daily_rows(first, last, value="1", status="reported"):
    return [{"date": (first + timedelta(days=offset)).isoformat(), "consumption_kwh": value, "status": status}
            for offset in range((last - first).days + 1)]


def dated(points, first=date(2026, 9, 1)):
    return [(first + timedelta(days=index), temperature, kwh) for index, (temperature, kwh) in enumerate(points)]


def write_output(temp, rows, total, hourly=None):
    output = Path(temp) / "20261001_120000"
    output.mkdir()
    (output / "summary.json").write_text(json.dumps({"outcome": "aux_energy_data", "daily": {
        "known_consumption_kwh": total}}), encoding="utf-8")
    csv = "date;consumption_kwh;status;source;partial\n" + "".join(
        f'{row["date"]};{row["consumption_kwh"]};{row["status"]};month_report;{row["status"] == "partial"}\n' for row in rows)
    (output / "energy_daily.csv").write_text(csv, encoding="utf-8-sig")
    if hourly:
        (output / "energy_hourly.csv").write_text("date;hour;consumption_kwh\n" + "".join(
            f"{day};{hour};{values.get(hour, '')}\n" for day, values in hourly.items() for hour in range(24)),
            encoding="utf-8-sig")
    return output


def build_at(now, temp, **options):
    with patch.object(mail, "datetime", wraps=datetime) as clock:
        clock.now.return_value = now
        return mail.build_message(temp, "sender@example.com", "recipient@example.com", **options)


def spaced(html):
    """The report keeps numbers and units together with &nbsp;; the assertions read it as plain text."""
    return html.replace("&nbsp;", " ")


def html_of(message):
    return spaced(message.get_body(preferencelist=("html",)).get_content())


def plain_of(message):
    return message.get_body(preferencelist=("plain",)).get_content()


class EmailTests(unittest.TestCase):
    def test_report_runs_only_at_budapest_midnight_on_wednesday_and_sunday(self):
        workflow = (Path(__file__).resolve().parents[1] / '.github/workflows/energy.yml').read_text(encoding='utf-8')
        schedule = re.search(r'schedule:\s+- cron: "([^"]+)"\s+timezone: "([^"]+)"', workflow)
        self.assertIsNotNone(schedule)
        minute, hour, day, month, weekdays = schedule[1].split()
        self.assertEqual((minute, hour, day, month), ('0', '0', '*', '*'))
        self.assertEqual({int(value) for value in weekdays.split(',')}, {0, 3})
        zone = ZoneInfo(schedule[2])
        self.assertEqual(zone.key, 'Europe/Budapest')
        for month, utc_hour in ((1, 23), (7, 22)):
            local = datetime(2026, month, 7, int(hour), int(minute), tzinfo=zone)
            utc = local.astimezone(ZoneInfo('UTC'))
            self.assertEqual(utc.hour, utc_hour)
            self.assertEqual(utc.day, local.day - 1)
        self.assertIn('--hourly-days 14', workflow)
        for name in ('ENERGY_PRICE_HUF_PER_KWH', 'WEATHER_LATITUDE', 'WEATHER_LONGITUDE'):
            self.assertIn(f'{name}: ${{{{ vars.{name} }}}}', workflow)

    def test_report_has_daily_values_partial_and_missing_days_and_csv(self):
        rows = [{"date": "2026-09-29", "consumption_kwh": "1.0", "status": "reported"},
                {"date": "2026-09-30", "consumption_kwh": "", "status": "no_data"},
                {"date": "2026-10-01", "consumption_kwh": "0.5", "status": "partial"}]
        with tempfile.TemporaryDirectory() as temp:
            output = write_output(temp, rows, "1.50")
            csv_bytes = (output / "energy_daily.csv").read_bytes()
            with patch.object(mail, "datetime", wraps=datetime) as clock:
                clock.now.return_value = datetime(2026, 10, 1, 14, 35, 27, tzinfo=ZoneInfo("Europe/Budapest"))
                message = mail.build_message(temp, "sender@example.com", "recipient@example.com", "success", "schedule")
                clock.now.assert_called_once_with(ZoneInfo("Europe/Budapest"))
        body = plain_of(message)
        self.assertIn(f"Telepítés óta (2026. szept. 29. óta): 1,50 kWh ≈ 54{NBSP}Ft", body)
        self.assertIn("2026. szept. 29., K: 1,00 kWh", body)
        self.assertIn("2026. szept. 30., Sze: ismeretlen (nincs adat)", body)
        self.assertIn("2026. okt. 1., Cs: 0,50 kWh (részleges)", body)
        self.assertIn("Ma eddig (részleges, a nap még tart): 0,50 kWh", body)
        self.assertIn("Napi medián: 1,00 kWh", body)
        self.assertIn("Hiányzó napok (nem 0 kWh): 2026. szept. 30. (nincs adat)", body)
        self.assertIn("Futás állapota: Sikeres, ütemezett indítás", body)
        self.assertNotIn("https://github.com", body)
        attachments = list(message.iter_attachments())
        self.assertEqual(len(attachments), 1)
        self.assertEqual(attachments[0].get_filename(), "energy_daily.csv")
        self.assertEqual(attachments[0].get_payload(decode=True), csv_bytes)
        parsed = BytesParser(policy=default).parsebytes(message.as_bytes())
        self.assertEqual(str(parsed["Subject"]), "AUX Aura energiariport • szept. 24–30.: 1,00 kWh • összesen: 1,50 kWh")
        html = html_of(parsed)
        self.assertIn("1,50 kWh", html)
        self.assertIn("Napi medián", html)
        self.assertNotIn("https://github.com", html)
        self.assertNotIn("<a ", html)
        images = [part for part in parsed.walk() if part.get_content_type() == "image/png"]
        self.assertEqual({part.get_filename() for part in images},
                         {"aux-logo.png", "daily_consumption.png", "activity_calendar.png"})
        for part in images:
            self.assertIn("cid:" + part["Content-ID"][1:-1], html)
            self.assertEqual(part.get_content_disposition(), "inline")
            self.assertTrue(part.get_payload(decode=True).startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertIn("Adatlefedettség: 50,00% (1/2 lezárt nap)", html)
        self.assertIn("1 lezárt naphoz nincs adat:</b> szept. 30. (nincs adat)", html)
        self.assertIn("Legkisebb használati nap", html)
        self.assertIn("keret felett", html)
        self.assertIn('alt="AUX"', html)
        self.assertIn('Heti összehasonlítás', html)
        self.assertIn('Még nem összehasonlítható', html)
        self.assertIn('Még nem összehasonlítható', body)
        self.assertIn('Nincs adat:</b>', html)
        self.assertIn('Részleges:</b>', html)
        self.assertNotIn('Lekérdezési hiba:</b>', html)

    def test_missing_output_reports_unknown_not_zero(self):
        with tempfile.TemporaryDirectory() as temp:
            message = build_at(datetime(2026, 12, 2, 14, 35, 27, tzinfo=ZoneInfo("Europe/Budapest")), temp,
                               workflow_status="failure")
        self.assertEqual(str(message["Subject"]), "AUX Aura energiariport • nov. 25. – dec. 1.: nincs mérési adat"
                                                  " • összesen: ismeretlen (nincs mérési eredmény)")
        body = plain_of(message)
        self.assertIn("A fogyasztás ismeretlen", body)
        self.assertIn("Futás állapota: Hibás", body)
        self.assertNotIn("összege: 0", body)
        self.assertEqual(list(message.iter_attachments()), [])
        images = [part for part in message.walk() if part.get_content_type() == "image/png"]
        self.assertEqual([part.get_filename() for part in images], ["aux-logo.png"])
        html = html_of(message)
        self.assertIn("—%", html)
        self.assertIn("Hibás", html)
        self.assertIn("Napi medián: — kWh", body)

    def test_statistics_exclude_partial_missing_and_invalid_values_but_include_zero(self):
        rows = [{"date": f"2026-10-0{day}", "consumption_kwh": value, "status": status} for day, (value, status) in enumerate((
            ("0", "reported"), ("1.2", "reported"), ("9", "reported"), ("", "no_data"),
            ("NaN", "reported"), ("-1", "reported"), ("50", "query_error")), 1)]
        rows.append({"date": "2026-10-10", "consumption_kwh": "100", "status": "partial"})
        stats = mail.daily_statistics(rows, date(2026, 10, 10))
        self.assertEqual((stats['average'], stats['median'], stats['peak'], stats['minimum']),
                         (Decimal("3.4"), Decimal("1.2"), Decimal("9"), Decimal("1.2")))
        self.assertEqual((stats['peak_date'], stats['minimum_date']), (date(2026, 10, 3), date(2026, 10, 2)))
        self.assertEqual((stats['active_days'], stats['zero_days'], len(stats['missing'])), (2, 1, 4))
        self.assertEqual(stats['today_partial'], 100)
        rows.insert(7, {"date": "2026-10-08", "consumption_kwh": "2.4", "status": "reported"})
        self.assertEqual(mail.daily_statistics(rows, date(2026, 10, 10))['median'], Decimal("1.8"))

    def test_daily_statistics_cover_only_the_last_30_closed_days(self):
        rows = daily_rows(date(2026, 9, 16), date(2026, 10, 21), "9") + daily_rows(date(2026, 10, 22), date(2026, 11, 21), "2")
        stats = mail.daily_statistics(rows, date(2026, 11, 22))
        self.assertEqual((stats['window_first'], stats['window_days'], stats['window_span']), (date(2026, 10, 23), 30, 30))
        self.assertEqual((stats['average'], stats['peak']), (2, 2))

    def test_statistics_without_complete_days_are_unknown(self):
        for rows in ([], [{"date": "2026-10-02", "consumption_kwh": "1", "status": "partial"}],
                     [{"date": "2026-10-01", "consumption_kwh": "", "status": "no_data"}]):
            with self.subTest(rows=rows):
                stats = mail.daily_statistics(rows, date(2026, 10, 2))
                for key in ('average', 'median', 'minimum', 'peak', 'weekly_total', 'weekly_change', 'monthly_total',
                            'previous_month_total', 'month_change'):
                    self.assertIsNone(stats[key], key)

    def test_weekly_comparison_requires_complete_periods_and_positive_baseline(self):
        report_date = date(2026, 11, 4)
        rows = [{"date": (report_date - timedelta(days=day)).isoformat(),
                 "consumption_kwh": "2" if day <= 7 else "1", "status": "reported"}
                for day in range(14, 0, -1)]
        stats = mail.daily_statistics(rows, report_date)
        self.assertEqual(stats['weekly_total'], 14)
        self.assertEqual(stats['weekly_days'], 7)
        self.assertEqual(stats['weekly_change'], 100)
        self.assertEqual(stats['weekly_previous_total'], 7)
        self.assertEqual(stats['weekly_difference'], 7)
        self.assertEqual(stats['monthly_total'], 6)
        self.assertEqual(stats['minimum_date'], date(2026, 10, 21))
        self.assertEqual(stats['peak_date'], date(2026, 10, 28))
        for status in ('no_data', 'partial', 'query_error', 'not_queried'):
            with self.subTest(status=status):
                rows[0]['status'] = status
                self.assertIsNone(mail.daily_statistics(rows, report_date)['weekly_change'])
        rows[0]['status'] = 'reported'
        for row in rows[:7]:
            row['consumption_kwh'] = '0'
        self.assertIsNone(mail.daily_statistics(rows, report_date)['weekly_change'])

    def test_weekly_trend_direction_zero_baseline_and_missing_days(self):
        report_date = date(2026, 11, 4)
        for current, previous, expected, headline in (
                ('2', '1', '↑ Növekedés · +100,00% · +7,00 kWh', '↑ 100,00% az előző héthez képest (+7,00 kWh)'),
                ('1', '2', '↓ Csökkenés · −50,00% · −7,00 kWh', '↓ 50,00% az előző héthez képest (−7,00 kWh)'),
                ('1', '1', '→ Nincs változás · 0,00 kWh eltérés', '→ Ugyanannyi, mint az előző héten'),
                ('0', '0', '→ Nincs változás · 0,00 kWh eltérés', '→ Ugyanannyi, mint az előző héten'),
                ('1', '0', '↑ Növekedés · százalék nem számítható: az előző hét 0 kWh · +7,00 kWh',
                 '↑ az előző héthez képest (+7,00 kWh)'),
                ('0', '1', '↓ Csökkenés · −100,00% · −7,00 kWh', '↓ 100,00% az előző héthez képest (−7,00 kWh)')):
            with self.subTest(current=current, previous=previous):
                rows = [{'date': (report_date - timedelta(days=day)).isoformat(),
                         'consumption_kwh': current if day <= 7 else previous, 'status': 'reported'}
                        for day in range(14, 0, -1)]
                stats = mail.daily_statistics(rows, report_date)
                self.assertEqual(mail.weekly_trend(stats), expected)
                self.assertEqual(mail.weekly_headline(stats), headline)
                for missing in (0, -1):
                    incomplete = rows[:]
                    incomplete[missing] = {**rows[missing], 'status': 'no_data'}
                    stats = mail.daily_statistics(incomplete, report_date)
                    self.assertIsNone(stats['weekly_difference'])
                    self.assertIn('Még nem összehasonlítható', mail.weekly_trend(stats))

    def test_weekly_trend_is_prominent_in_html_subject_and_plain_email(self):
        report_date = date(2026, 11, 4)
        rows = [{"date": (report_date - timedelta(days=day)).isoformat(),
                 "consumption_kwh": "1" if day <= 7 else "2", "status": "reported"} for day in range(14, 0, -1)]
        with tempfile.TemporaryDirectory() as temp:
            write_output(temp, rows, "21")
            message = build_at(datetime(2026, 11, 4, tzinfo=ZoneInfo('Europe/Budapest')), temp)
        self.assertEqual(str(message["Subject"]),
                         "AUX Aura energiariport • okt. 28. – nov. 3.: 7,00 kWh (↓ 50,00%) • összesen: 21,00 kWh")
        html, body = html_of(message), plain_of(message)
        for content in (html, body):
            self.assertIn('↓ Csökkenés · −50,00% · −7,00 kWh', content)
            self.assertIn('Előző 7 nap', content)
        self.assertIn('Előző 7 nap (okt. 21–27.): 14,00 kWh (7/7 nap)', body)
        self.assertIn('↓ 50,00% az előző héthez képest (−7,00 kWh)', html)
        self.assertLess(html.index('Heti összehasonlítás'), html.index('Napi fogyasztás · utolsó'))
        self.assertLess(html.index('Napi fogyasztás · utolsó'), html.index('Napi értékek'))
        self.assertIn('okt. 28. – nov. 3.', html)
        self.assertIn('okt. 21–27.', html)

    def test_calendar_boundaries_and_partial_today(self):
        for report_date in (date(2027, 1, 1), date(2026, 3, 29), date(2026, 10, 25), date(2028, 3, 1), date(2026, 11, 3)):
            with self.subTest(report_date=report_date):
                rows = [{"date": (report_date - timedelta(days=day)).isoformat(),
                         "consumption_kwh": "1", "status": "reported"} for day in range(7, 0, -1)]
                rows.append({"date": report_date.isoformat(), "consumption_kwh": "100", "status": "partial"})
                stats = mail.daily_statistics(rows, report_date)
                self.assertEqual(stats['weekly_total'], 7)
                self.assertEqual(stats['average'], 1)
                self.assertEqual(stats['today_partial'], 100)
                yesterday = report_date - timedelta(days=1)
                self.assertEqual(stats['monthly_total'], min(7, yesterday.day))
                self.assertEqual(stats['month_whole'], report_date.day == 1)
                self.assertEqual(mail.month_labels(stats)[0].split()[0], mail.MONTH_NAMES[yesterday.month - 1].capitalize())

    def test_month_comparison_uses_same_days_of_previous_month(self):
        rows = daily_rows(date(2026, 10, 1), date(2026, 10, 31), "1") + daily_rows(date(2026, 11, 1), date(2026, 11, 30), "2")
        stats = mail.daily_statistics(rows, date(2026, 11, 22))
        self.assertEqual((stats['monthly_total'], stats['month_compare_total'], stats['month_change']), (42, 21, 100))
        self.assertEqual((stats['previous_month_total'], stats['previous_month_days'], stats['previous_month_span']), (31, 31, 31))
        self.assertEqual(mail.month_labels(stats), ("November eddig", "Október összesen", "okt. 1–21.: 21,00 kWh · ↑ 100,00%"))
        whole = mail.daily_statistics(rows, date(2026, 12, 1))
        self.assertEqual((whole['monthly_total'], whole['month_compare_total'], whole['month_change']), (60, 30, 100))
        self.assertEqual(mail.month_labels(whole)[0], "November (teljes hónap)")
        rows[4] = {**rows[4], "status": "no_data"}
        gap = mail.daily_statistics(rows, date(2026, 11, 22))
        self.assertIsNone(gap['month_change'])
        self.assertEqual(gap['previous_month_days'], 30)
        self.assertIn("nem összehasonlítható", mail.month_labels(gap)[2])

    def test_monthly_overview_marks_incomplete_months_and_daily_average(self):
        rows = daily_rows(date(2026, 9, 16), date(2026, 9, 30), "2") + daily_rows(date(2026, 10, 1), date(2026, 10, 31), "1") \
            + daily_rows(date(2026, 11, 1), date(2026, 11, 22), "3")
        rows[20] = {**rows[20], "status": "no_data"}
        months = mail.daily_statistics(rows, date(2026, 11, 22))['months']
        self.assertEqual([(month['month'], month['total'], month['days'], month['span'], month['complete']) for month in months],
                         [(date(2026, 9, 1), 30, 15, 15, False), (date(2026, 10, 1), 30, 30, 31, True),
                          (date(2026, 11, 1), 63, 21, 21, False)])
        self.assertEqual(months[0]['average'], 2)

    def test_zero_week_is_known_but_empty_week_is_unknown(self):
        rows = [{"date": "2026-11-03", "consumption_kwh": "0", "status": "reported"}]
        stats = mail.daily_statistics(rows, date(2026, 11, 4))
        self.assertEqual(stats['weekly_total'], 0)
        self.assertEqual(stats['monthly_total'], 0)
        self.assertEqual(stats['coverage'], 100)
        self.assertIsNone(stats['minimum'])
        self.assertEqual(stats['zero_days'], 1)
        stats = mail.daily_statistics(rows, date(2026, 12, 4))
        self.assertIsNone(stats['weekly_total'])
        self.assertIsNone(stats['monthly_total'])

    def test_html_keeps_recent_rows_in_reverse_order_with_data_bars(self):
        rows = daily_rows(date(2026, 10, 1), date(2026, 10, 31))
        rows[-1] = {**rows[-1], "consumption_kwh": "2"}
        rows[-2] = {**rows[-2], "consumption_kwh": "", "status": "not_queried"}
        generated = datetime(2026, 11, 1, tzinfo=ZoneInfo("Europe/Budapest"))
        html = spaced(mail.html_report(mail.daily_statistics(rows, generated.date()), Decimal(31), None,
                                       {"logo": "logo"}, "success", "", generated))
        table = html.split('Legutóbbi 14 nap')[1].split('</tbody></table>')[0]
        self.assertEqual(table.count('<tr><td style="padding:9px'), 14)
        self.assertLess(table.index('okt. 31.'), table.index('okt. 18.'))
        self.assertNotIn('okt. 17.', table)
        self.assertIn('width="100%" style="height:8px;', table)
        self.assertIn('width="50%" style="height:8px;', table)
        self.assertIn('Nem lekérdezett', table)
        self.assertIn('Nem lekérdezett:</b>', html)

    def test_html_escapes_values_and_rejects_unsafe_links(self):
        rows = [{"date": "2026-10-01", "consumption_kwh": "0", "status": "<script>alert(1)</script>"}]
        generated = datetime(2026, 10, 2, tzinfo=ZoneInfo("Europe/Budapest"))
        html = mail.html_report(mail.daily_statistics(rows, generated.date()), Decimal(0), None,
                                {"logo": "logo"}, "<script>", "<script>", generated)
        self.assertNotIn("<script>", html)
        self.assertNotIn("javascript:", html)
        self.assertIn("Ismeretlen", html)

    def test_hungarian_dates_and_forint_estimates(self):
        self.assertEqual(mail.hu_date(date(2026, 11, 21), weekday=True), "nov. 21., Szo")
        self.assertEqual(mail.hu_date(date(2026, 9, 16), year=True), "2026. szept. 16.")
        self.assertEqual(mail.hu_range(date(2026, 11, 15), date(2026, 11, 21)), "nov. 15–21.")
        self.assertEqual(mail.hu_range(date(2026, 10, 26), date(2026, 11, 1)), "okt. 26. – nov. 1.")
        self.assertEqual(mail.hu_range(date(2026, 12, 28), date(2027, 1, 3)), "2026. dec. 28. – 2027. jan. 3.")
        self.assertEqual(mail.hu_range(date(2026, 9, 16), date(2026, 11, 21), year=True), "2026. szept. 16. – nov. 21.")
        self.assertEqual(mail.display_huf(Decimal("6856.6")), f"6{NBSP}857{NBSP}Ft")
        self.assertEqual(mail.cost_text(Decimal("32.5"), None, market=True),
                         f"≈ 1{NBSP}170{NBSP}Ft (keret felett ≈ 2{NBSP}278{NBSP}Ft)")
        self.assertEqual(mail.cost_text(Decimal("32.5"), Decimal("23.5"), market=True), f"≈ 764{NBSP}Ft")
        self.assertEqual(mail.cost_text(None, None), "")
        self.assertEqual(mail.display_celsius(Decimal("-3.25")), f"−3,2{NBSP}°C")
        self.assertEqual(mail.display_celsius(Decimal("-0.04")), f"0,0{NBSP}°C")

    def test_price_override_replaces_default_tariff(self):
        rows = daily_rows(date(2026, 11, 8), date(2026, 11, 21), "2")
        with tempfile.TemporaryDirectory() as temp:
            write_output(temp, rows, "28")
            message = build_at(datetime(2026, 11, 22, tzinfo=ZoneInfo("Europe/Budapest")), temp, price=Decimal("23.5"))
        html, body = html_of(message), plain_of(message)
        self.assertIn("23,50 Ft/kWh beállított árral", html)
        self.assertNotIn("keret felett", html)
        self.assertIn(f"≈ 329{NBSP}Ft", body)

    def test_report_settings_parse_price_and_location(self):
        self.assertEqual(mail.report_settings({"ENERGY_PRICE_HUF_PER_KWH": " 36,2 ", "WEATHER_LATITUDE": "47,5",
                                               "WEATHER_LONGITUDE": "19.04"}), (Decimal("36.2"), (47.5, 19.04)))
        self.assertEqual(mail.report_settings({"WEATHER_LATITUDE": "47.5"}), (None, None))
        for value in ("abc", "-1", "0", "NaN"):
            with self.subTest(value=value), contextlib.redirect_stderr(io.StringIO()) as log:
                self.assertEqual(mail.report_settings({"ENERGY_PRICE_HUF_PER_KWH": value}), (None, None))
                self.assertIn("ENERGY_PRICE_HUF_PER_KWH", log.getvalue())
        with contextlib.redirect_stderr(io.StringIO()) as log:
            self.assertEqual(mail.report_settings({"WEATHER_LATITUDE": "x", "WEATHER_LONGITUDE": "19"}), (None, None))
        self.assertIn("WEATHER_LATITUDE", log.getvalue())

    def test_energy_signature_finds_heating_and_cooling_change_points(self):
        heating = mail.energy_signature(dated([(t / 2, 0.2 + 0.5 * max(0, 14 - t / 2)) for t in range(-10, 41)]))
        self.assertEqual((heating["heat_point"], heating["cooling"], heating["days"]), (14, 0, 51))
        self.assertAlmostEqual(heating["heating"], 0.5)
        self.assertAlmostEqual(heating["base"], 0.2)
        self.assertAlmostEqual(heating["r2"], 1)
        self.assertAlmostEqual(mail.signature_kwh(heating, Decimal(10)), 2.2)
        self.assertAlmostEqual(mail.signature_kwh(heating, 30), 0.2)
        cooling = mail.energy_signature(dated([(t / 2, 0.1 + 0.4 * max(0, t / 2 - 22)) for t in range(30, 65)]))
        self.assertEqual((cooling["cool_point"], cooling["heating"]), (22, 0))
        self.assertAlmostEqual(cooling["cooling"], 0.4)
        both = mail.energy_signature(dated([(t, 0.3 + 0.5 * max(0, 12 - t) + 0.4 * max(0, t - 24)) for t in range(-2, 33)]))
        self.assertEqual((both["heat_point"], both["cool_point"]), (12, 24))
        self.assertAlmostEqual(mail.signature_kwh(both, 18), 0.3)

    def test_energy_signature_needs_enough_days_spread_and_weather_link(self):
        line = [(t, 0.5 * max(0, 14 - t)) for t in range(-5, 20)]
        self.assertIsNotNone(mail.energy_signature(dated(line)))
        for points in (line[:20], [(10 + t / 10, 0.5 * (14 - 10 - t / 10)) for t in range(40)],
                       [(t, 1 + t % 2) for t in range(-5, 20)], [(t, 0) for t in range(-5, 20)]):
            with self.subTest(points=points[:2]):
                self.assertIsNone(mail.energy_signature(dated(points)))
        every_other_day = [(date(2026, 9, 1) + timedelta(days=2 * index), t, kwh) for index, (t, kwh) in enumerate(line)]
        self.assertIsNone(mail.energy_signature(every_other_day))

    def test_energy_signature_judges_weekly_totals_so_on_off_days_average_out(self):
        weekly, habit = (16, 12, 8, 4, 0, 10, 6, 2, 14, 18), (0, 2, 0.5, 1.5, 0, 2, 1)
        points = [(weekly[index // 7], (0.2 + 0.5 * max(0, 14 - weekly[index // 7])) * habit[index % 7])
                  for index in range(70)]
        model = mail.energy_signature(dated(points))
        self.assertIsNotNone(model)
        self.assertGreater(model["r2"], 0.8)
        kwh = [value for _, value in points]
        daily_error = sum((value - mail.signature_kwh(model, t)) ** 2 for t, value in points)
        mean = sum(kwh) / len(kwh)
        self.assertLess(1 - daily_error / sum((value - mean) ** 2 for value in kwh), 0.5)

    def test_weather_adjusted_week_and_forecast(self):
        report_date = date(2026, 12, 2)
        temperatures = {report_date + timedelta(days=offset): Decimal(offset % 21 - 2) for offset in range(-91, 7)}
        for offset in range(1, 15):
            temperatures[report_date - timedelta(days=offset)] = Decimal(12 if offset <= 7 else 0)
        model = lambda day: 0.2 + 0.5 * max(0, 14 - float(temperatures[day]))
        rows = [{"date": day.isoformat(), "consumption_kwh": f"{model(day):.4f}", "status": "reported"}
                for day in sorted(temperatures) if day < report_date]
        stats = mail.daily_statistics(rows, report_date, temperatures)
        self.assertEqual((stats["signature"]["heat_point"], stats["signature"]["days"]), (14, 84))
        self.assertEqual((stats["expected_week"], stats["expected_verdict"]), (Decimal("8.4"), 0))
        self.assertEqual(mail.weather_verdict(stats), "Az időjárást figyelembe véve szokásos hét")
        self.assertEqual((stats["weather_effect"], stats["usage_effect"]), (Decimal(-42), 0))
        self.assertEqual(len(stats["weather_weeks"]), 12)
        self.assertEqual(stats["weather_weeks"][-1], (report_date - timedelta(days=7), Decimal("8.4"), Decimal("8.4"), 12))
        self.assertEqual([day for day, *_ in stats["forecast"]], [report_date + timedelta(days=offset) for offset in range(7)])
        self.assertEqual(stats["forecast"][0][1:], (Decimal(-2), Decimal("8.2")))
        self.assertEqual(stats["forecast_total"], sum(value for *_, value in stats["forecast"]))
        self.assertTrue(mail.forecast_summary(stats, None).startswith("Következő 7 nap (dec. 2–8.): várhatóan kb. 46,9 kWh ≈ "))
        self.assertEqual(mail.forecast_detail(stats), f"Valószínű tartomány: 46,9–46,9 kWh · átlagosan 1,0{NBSP}°C · "
                                                      "kb. 458%-kal több, mint az utolsó 7 napban")
        for row in rows[-7:]:
            row["consumption_kwh"] = str(Decimal(row["consumption_kwh"]) * Decimal("1.3"))
        stats = mail.daily_statistics(rows, report_date, temperatures)
        self.assertEqual((stats["expected_verdict"], stats["expected_change"]), (1, 30))
        self.assertEqual(mail.weather_lines(stats), [
            f"Napi átlaghőmérséklet: 12,0{NBSP}°C (előző hét: 0,0{NBSP}°C)",
            "Az időjárást figyelembe véve 30%-kal több a szokásosnál: ilyen időben kb. 8,4 kWh a szokásos "
            "(általában 8,4–8,4 kWh), a tényleges 10,92 kWh"])
        self.assertEqual(mail.weather_effect_line(stats),
                         "Ebből kb. −42,0 kWh a melegebb idő, kb. +2,5 kWh a több használat miatt")
        del temperatures[report_date + timedelta(days=6)], temperatures[report_date - timedelta(days=3)]
        stats = mail.daily_statistics(rows, report_date, temperatures)
        self.assertEqual((stats["forecast"], stats["expected_week"], mail.weather_verdict(stats)), ([], None, ""))
        self.assertIsNotNone(stats["signature"])

    def test_weather_service_response_and_failure(self):
        response = MagicMock()
        response.__enter__.return_value = io.BytesIO(json.dumps({"daily": {
            "time": ["2026-11-20", "2026-11-21"], "temperature_2m_max": [10.5, None],
            "temperature_2m_min": [2.5, 1.0]}}).encode())
        with patch.object(mail.urllib.request, "urlopen", return_value=response) as urlopen:
            temperatures = mail.daily_temperatures(47.5, 19.04, date(2026, 11, 20), date(2026, 11, 21), "Europe/Budapest")
        self.assertEqual(temperatures, {date(2026, 11, 20): Decimal("6.5")})
        url = urlopen.call_args[0][0]
        self.assertTrue(url.startswith("https://api.open-meteo.com/v1/forecast?"))
        self.assertIn("start_date=2026-11-20", url)
        with patch.object(mail.urllib.request, "urlopen", side_effect=OSError("offline")) as urlopen, \
                patch.object(mail.time, "sleep") as sleep, contextlib.redirect_stderr(io.StringIO()) as log:
            self.assertEqual(mail.daily_temperatures(47.5, 19.04, date(2026, 11, 20), date(2026, 11, 21), "Europe/Budapest"), {})
        self.assertIn("időjárási adatok nem érhetők el (OSError)", log.getvalue())
        self.assertEqual((urlopen.call_count, sleep.call_count), (3, 2))

    def test_weather_retries_a_rate_limit_but_not_a_rejected_request(self):
        def error(code, body):
            return urllib.error.HTTPError("https://example.test/?latitude=47.5", code, "", {}, io.BytesIO(body))
        request = (47.5, 19.04, date(2026, 11, 20), date(2026, 11, 20), "Europe/Budapest")
        limit = b'{"error": true, "reason": "Daily API request limit exceeded."}'
        response = MagicMock()
        response.__enter__.return_value = io.BytesIO(json.dumps({"daily": {
            "time": ["2026-11-20"], "temperature_2m_max": [10], "temperature_2m_min": [2]}}).encode())
        with patch.object(mail.time, "sleep"):
            with patch.object(mail.urllib.request, "urlopen", side_effect=[error(429, limit), response]):
                self.assertEqual(mail.fetch_temperatures(*request), {date(2026, 11, 20): Decimal(6)})
            for code, body, calls, cause in ((429, limit, 3, "(HTTP 429: Daily API request limit exceeded.)"),
                                             (502, b"", 3, "(HTTP 502)"), (400, b"47.5", 1, "(HTTP 400)")):
                with self.subTest(code=code), contextlib.redirect_stderr(io.StringIO()) as log, \
                        patch.object(mail.urllib.request, "urlopen",
                                     side_effect=[error(code, body) for _ in range(3)]) as urlopen:
                    self.assertEqual(mail.daily_temperatures(*request), {})
                    self.assertEqual(urlopen.call_count, calls)
                    self.assertIn(cause, log.getvalue())
                    self.assertNotIn("47.5", log.getvalue())

    def test_weather_is_credited_and_charted_when_location_is_set(self):
        report_date = date(2026, 12, 2)
        temperatures = {report_date + timedelta(days=offset): Decimal(offset % 21 - 2) for offset in range(-91, 7)}
        rows = [{"date": day.isoformat(), "consumption_kwh": f"{0.2 + 0.5 * max(0, 14 - float(value)):.4f}",
                 "status": "reported"} for day, value in sorted(temperatures.items()) if day < report_date]
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(mail, "daily_temperatures", return_value=temperatures) as weather:
            write_output(temp, rows, "400")
            message = build_at(datetime(2026, 12, 2, tzinfo=ZoneInfo("Europe/Budapest")), temp, location=(47.5, 19.04))
        weather.assert_called_once_with(47.5, 19.04, date(2026, 9, 2), date(2026, 12, 8), "Europe/Budapest")
        html, body = html_of(message), plain_of(message)
        self.assertIn("Open-Meteo.com (CC BY 4.0)", html)
        self.assertIn("Időjárás-összevetés:</b>", html)
        self.assertIn("Alul a napi átlaghőmérséklet.", html)
        hero, weekly = html.split("Heti összehasonlítás")[:2]
        self.assertIn("Ebből kb. −19,5 kWh a melegebb idő, kb. +0,0 kWh a több használat miatt", hero)
        self.assertIn("Az időjárást figyelembe véve szokásos hét", hero)
        rows_in_order = [weekly.index(label) for label in ("Előző 7 nap", "Melegebb idő", "Több használat", "Utolsó 7 nap",
                                                           "Ilyen időben szokásos")]
        self.assertEqual(rows_in_order, sorted(rows_in_order))
        for section in ("Heti összehasonlítás", "Előrejelzés · következő 7 nap", "Mennyit számít az időjárás?",
                        "Napi fogyasztás · utolsó"):
            self.assertIn(section, html)
        self.assertLess(html.index("Heti összehasonlítás"), html.index("Előrejelzés · következő 7 nap"))
        self.assertLess(html.index("Előrejelzés · következő 7 nap"), html.index("Mennyit számít az időjárás?"))
        self.assertLess(html.index("Mennyit számít az időjárás?"), html.index("Napi fogyasztás · utolsó"))
        self.assertIn(f"A klíma kb. 14,0{NBSP}°C napi átlaghőmérséklet alatt kezd fűteni", body)
        self.assertIn("Ebből kb. −19,5 kWh a melegebb idő", body)
        self.assertIn("Következő 7 nap (dec. 2–8.): várhatóan kb.", body)
        self.assertIn(f"dec. 2., Sze: −2,0{NBSP}°C → kb. 8,2 kWh", body)
        images = {part.get_filename() for part in message.walk() if part.get_content_type() == "image/png"}
        self.assertIn("weather_weeks.png", images)

    def test_floating_bar_starts_after_an_offset(self):
        self.assertIn('<td width="25%" style="font-size:0;line-height:0;">&nbsp;</td><td width="25%" style="height:14px;',
                      mail.bar(0.5, "#000", 14, 0.25))
        self.assertNotIn('width="0%"', mail.bar(0.5, "#000"))

    def test_hourly_activity_shows_which_hours_the_unit_was_on(self):
        rows = daily_rows(date(2026, 11, 17), date(2026, 11, 21), "2")
        rows[1] = {**rows[1], "consumption_kwh": "0"}
        rows[2] = {**rows[2], "consumption_kwh": "", "status": "no_data"}
        hourly = {"2026-11-20": {7: "0.5", 18: "0.75", 19: "0.75"}, "2026-11-21": {0: "1", 23: "1"},
                  "2026-11-17": {10: "2"}, "2026-10-01": {1: "9"}}
        with tempfile.TemporaryDirectory() as temp:
            output = write_output(temp, rows, "6", hourly)
            self.assertEqual(mail.read_hourly(output / "energy_hourly.csv")[date(2026, 11, 20)][:8],
                             [None] * 7 + [Decimal("0.5")])
            message = build_at(datetime(2026, 11, 22, tzinfo=ZoneInfo("Europe/Budapest")), temp)
        images = {part.get_filename() for part in message.walk() if part.get_content_type() == "image/png"}
        self.assertEqual(images, {"aux-logo.png", "daily_consumption.png", "activity_calendar.png", "hourly_activity.png"})
        html, body = html_of(message), plain_of(message)
        self.assertIn("Mikor volt bekapcsolva a klíma?", html)
        self.assertLess(html.index("Mikor volt bekapcsolva"), html.index("Aktivitási naptár"))
        self.assertLess(html.index("Aktivitási naptár"), html.index("Napi fogyasztás · utolsó"))
        table = html.split('Legutóbbi 14 nap')[1].split('</tbody></table>')[0]
        self.assertIn('<b>3 óra</b> · <span style="white-space:nowrap;">7–8</span>, <span style="white-space:nowrap;">18–20</span> óra között', table)
        self.assertIn('<b>2 óra</b> · <span style="white-space:nowrap;">0–1</span>, <span style="white-space:nowrap;">23–24</span> óra között', table)
        self.assertIn("Egész nap kikapcsolva", table)
        self.assertIn("Bekapcsolt óra:</b>", html)
        self.assertIn("nov. 20., P: 7:00–8:00, 18:00–20:00 (3 óra)", body)
        self.assertIn("nov. 18., Sze: egész nap kikapcsolva", body)
        self.assertIn("nov. 19., Cs: nincs óránkénti adat", body)
        self.assertNotIn("Bekapcsolva az utolsó 7 napban", body)

    def test_hourly_statistics_treat_hours_without_record_as_off(self):
        report_date = date(2026, 11, 22)
        rows = daily_rows(report_date - timedelta(days=7), report_date - timedelta(days=1), "1")
        hourly = {report_date - timedelta(days=day): [None] * 24 for day in range(1, 8)}
        hourly[report_date - timedelta(days=1)][9] = Decimal("0.6")
        hourly[report_date - timedelta(days=1)][10] = Decimal("0.4")
        hourly[report_date - timedelta(days=3)][20] = Decimal("1")
        stats = mail.daily_statistics(rows, report_date, hourly=hourly)
        self.assertEqual(stats["recent"][0], report_date - timedelta(days=1))
        self.assertEqual((stats["weekly_on_hours"], stats["weekly_on_days"]), (3, 2))
        self.assertEqual(mail.on_ranges(stats["hours"][report_date - timedelta(days=1)]), "9:00–11:00")
        self.assertEqual(mail.on_ranges([Decimal(1)] * 24), "0:00–24:00")
        self.assertEqual(mail.daily_statistics(rows, report_date)["hours"], {})
        del hourly[report_date - timedelta(days=5)]
        self.assertIsNone(mail.daily_statistics(rows, report_date, hourly=hourly)["weekly_on_hours"])

    def test_month_end_projection_uses_forecast_then_its_average(self):
        report_date = date(2026, 12, 2)
        rows = daily_rows(date(2026, 11, 1), date(2026, 12, 1), "3")
        stats = mail.daily_statistics(rows, report_date)
        self.assertEqual((stats["projection"], stats["projection_days"]), (93, 30))
        temperatures = {report_date + timedelta(days=offset): Decimal(offset % 21 - 2) for offset in range(-91, 7)}
        rows = [{"date": day.isoformat(), "consumption_kwh": f"{0.2 + 0.5 * max(0, 14 - float(value)):.4f}",
                 "status": "reported"} for day, value in sorted(temperatures.items()) if day < report_date]
        stats = mail.daily_statistics(rows, report_date, temperatures)
        self.assertEqual(stats["projection"], stats["monthly_total"] + stats["forecast_total"] + stats["forecast_total"] / 7 * 23)
        self.assertIsNone(mail.daily_statistics(rows, date(2026, 12, 1), temperatures)["projection"])
        rows[-1] = {**rows[-1], "consumption_kwh": "", "status": "no_data"}
        self.assertIsNone(mail.daily_statistics(rows, report_date, temperatures)["projection"])

    def test_usage_patterns_and_records(self):
        report_date = date(2026, 11, 23)  # Monday
        rows = daily_rows(date(2026, 11, 2), date(2026, 11, 22), "1")
        for index, value in ((2, "0"), (12, "8"), (13, "")):
            rows[index] = {**rows[index], "consumption_kwh": value, "status": "reported" if value else "no_data"}
        hourly = {report_date - timedelta(days=back): [None] * 24 for back in range(1, 15)}
        for hours in hourly.values():
            hours[19] = Decimal("0.75")
            hours[7] = Decimal("0.25")
        stats = mail.daily_statistics(rows, report_date, hourly=hourly)
        self.assertEqual(stats["records"], {"day": (8, date(2026, 11, 14)), "week": (14, date(2026, 11, 8)),
                                            "hour": (Decimal("0.75"), date(2026, 11, 22), 19), "streak": (10, date(2026, 11, 14))})
        self.assertEqual((stats["weekdays"][2], stats["weekdays"][5], stats["weekdays"][6]),
                         ((Decimal(2) / 3, 3), (Decimal(10) / 3, 3), (1, 2)))
        self.assertEqual((stats["on_average"], stats["hour_profile"][19], stats["weekly_previous_on_hours"]),
                         (Decimal("0.5"), Decimal("0.75"), 14))
        self.assertEqual(mail.daypart_line(stats),
                         "A legtöbbet este (18–24 óra) fogyaszt: ekkorra esik az utolsó 14 nap fogyasztásának 75%-a.")
        self.assertEqual(mail.weekday_line(stats),
                         "Átlagosan szombaton fogyaszt a legtöbbet (3,3 kWh), szerdán a legkevesebbet (0,7 kWh).")
        empty = mail.daily_statistics([], report_date)
        self.assertEqual((mail.record_rows(empty), mail.key_tiles(empty, None), mail.weekday_line(empty), mail.daypart_line(empty)),
                         ([], [], "", ""))

    def test_standby_days_count_in_totals_but_not_as_use(self):
        report_date = date(2026, 11, 22)
        rows = daily_rows(report_date - timedelta(days=14), report_date - timedelta(days=1), "2")
        hourly = {report_date - timedelta(days=back): [None] * 8 + [Decimal(1)] * 2 + [None] * 14 for back in range(1, 15)}
        for back, value in ((1, "0.0312"), (3, "0.0938")):
            rows[-back] = {**rows[-back], "consumption_kwh": value}
            hourly[report_date - timedelta(days=back)] = [Decimal(value)] + [None] * 23
        rows[-5] = {**rows[-5], "consumption_kwh": "0.1"}
        stats = mail.daily_statistics(rows, report_date, hourly=hourly)
        self.assertEqual((stats["weekly_total"], stats["active_days"], stats["zero_days"]), (Decimal("8.2250"), 12, 2))
        self.assertEqual((stats["weekly_on_days"], stats["weekly_on_hours"], stats["on_average"]), (5, 10, 1))
        self.assertEqual((stats["minimum"], stats["records"]["streak"]), (Decimal("0.1"), (11, date(2026, 11, 18))))
        self.assertEqual(mail.on_ranges(stats["hours"][date(2026, 11, 21)]), "")
        self.assertIn("nem ment a klíma", mail.key_tiles(stats, None)[0][3])

    def test_further_statistics(self):
        report_date = date(2026, 11, 23)  # Monday
        rows = daily_rows(report_date - timedelta(days=60), report_date - timedelta(days=31), "2") \
            + daily_rows(report_date - timedelta(days=30), report_date - timedelta(days=1), "3")
        rows[-1] = {**rows[-1], "consumption_kwh": "9"}
        rows[-2] = {**rows[-2], "consumption_kwh": "0.03"}
        hourly = {report_date - timedelta(days=back): [None] * 24 for back in range(1, 15)}
        for hour in (22, 23):
            hourly[report_date - timedelta(days=5)][hour] = Decimal(1)
        for hour in (0, 1, 8):
            hourly[report_date - timedelta(days=4)][hour] = Decimal(1)
        temperatures = {report_date - timedelta(days=back): Decimal(back) for back in range(1, 40)}
        stats = mail.daily_statistics(rows, report_date, temperatures, hourly)
        self.assertEqual((stats["earlier_average"], stats["average"]), (2, Decimal("93.03") / 30))
        self.assertEqual((stats["day_bands"], stats["over_quota_days"]), ([1, 0, 28, 0, 1], 1))
        self.assertEqual(stats["coldest_day"], date(2026, 11, 22))
        # The run goes on over midnight and is one start; the evening hour is the second.
        self.assertEqual(stats["longest_run"], (4, date(2026, 11, 19), 2))
        self.assertEqual((stats["daily_on_hours"], stats["daily_starts"]), (5 / 14, 2 / 14))
        extra = {label: value for label, value, _ in mail.extra_rows(stats, None)}
        self.assertEqual((extra["30 napos átlag változása"], extra["Napok a napi keret felett"], extra["Leghosszabb egyhuzamban"]),
                         ("+55%", "1 nap", "4 óra"))
        self.assertNotIn("Napok a napi keret felett", [label for label, *_ in mail.extra_rows(stats, Decimal(40))])
        self.assertIsNone(mail.daily_statistics(rows[6:], report_date)["earlier_average"])
        empty = mail.daily_statistics([], report_date)
        self.assertEqual((mail.extra_rows(empty, None), mail.band_rows(empty)), ([], []))

    def test_numbers_never_break_away_from_their_units(self):
        self.assertEqual(mail.keep_together("kb. +6,6 kWh ≈ 23 Ft, <b>28</b> napon, dec. 29."),
                         "kb.&nbsp;+6,6&nbsp;kWh ≈&nbsp;23&nbsp;Ft, <b>28</b>&nbsp;napon, dec.&nbsp;29.")
        self.assertEqual(mail.keep_together('<b>1,5</b> <span style="x">kWh</span>'), '<b>1,5</b>&nbsp;<span style="x">kWh</span>')

    def test_upright_columns_scale_to_the_largest_value(self):
        html = mail.columns([Decimal(0), Decimal(1), Decimal(2), None], ["a", "b"], "#123456", 50)
        self.assertEqual(re.findall(r"height:(\d+)px;background:(#\w+)", html),
                         [("1", mail.LEVELS[0]), ("25", "#123456"), ("50", "#123456"), ("1", mail.LEVELS[0])])
        self.assertEqual(html.count('colspan="2"'), 2)

    def test_activity_levels_and_calendar_cover_a_rolling_year(self):
        self.assertEqual([mail.level(Decimal(value), mail.DAY_LIMITS) for value in ("0", "0.1", "2", "2.1", "5", "8", "13")],
                         [0, 1, 1, 2, 2, 3, 4])
        self.assertIsNone(mail.level(None, mail.HOUR_LIMITS))
        self.assertEqual(mail.level_labels(mail.HOUR_LIMITS, "kikapcsolva", "kWh/óra"),
                         ("kikapcsolva", "≤ 0,25", "0,25–0,5", "0,5–1", "> 1 kWh/óra"))
        stats = mail.daily_statistics(daily_rows(date(2026, 9, 16), date(2026, 11, 21)), date(2026, 11, 22))
        start = mail.calendar_start(stats)
        self.assertEqual((start.weekday(), (stats["yesterday"] - start).days // 7), (0, 52))
        picture = mail.calendar_png(stats)
        self.assertTrue(picture.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(Image.open(io.BytesIO(picture)).mode, "P")

    def test_price_basis_is_printed_next_to_the_estimate(self):
        rows = daily_rows(date(2026, 11, 8), date(2026, 11, 21), "2")
        with tempfile.TemporaryDirectory() as temp:
            write_output(temp, rows, "28")
            message = build_at(datetime(2026, 11, 22, tzinfo=ZoneInfo("Europe/Budapest")), temp)
        note = "Számolt ár: 36,00 Ft/kWh (rezsicsökkentett A1, bruttó) · keret felett: 70,10 Ft/kWh · alapdíj nélkül"
        html, body = html_of(message), plain_of(message)
        self.assertEqual(html.count(note), 2)
        self.assertIn(note, body)
        self.assertIn("napi 6,91 kWh", html)
        self.assertIn(f"14,00 kWh (7/7 nap) ≈ 504{NBSP}Ft (keret felett ≈ 981{NBSP}Ft)", body)
        self.assertIn(f"28,00 kWh ≈ 1{NBSP}008{NBSP}Ft", body)
        self.assertEqual(mail.price_note(Decimal("23.5")), "Számolt ár: 23,50 Ft/kWh (beállított ár) · alapdíj nélkül")

    def test_status_explanations_only_for_statuses_in_the_report(self):
        rows = daily_rows(date(2026, 11, 1), date(2026, 11, 21))
        generated = datetime(2026, 11, 22, tzinfo=ZoneInfo("Europe/Budapest"))
        html = mail.html_report(mail.daily_statistics(rows, generated.date()), Decimal(21), None,
                                {"logo": "logo"}, "success", "", generated)
        for label in ("Részleges:</b>", "Nincs adat:</b>", "Lekérdezési hiba:</b>", "Nem lekérdezett:</b>", "nincs adat:</b>"):
            self.assertNotIn(label, html)
        rows[3] = {**rows[3], "consumption_kwh": "", "status": "query_error"}
        html = mail.html_report(mail.daily_statistics(rows, generated.date()), Decimal(20), None,
                                {"logo": "logo"}, "success", "", generated)
        self.assertIn("Lekérdezési hiba:</b>", html)
        self.assertNotIn("Nincs adat:</b>", html)

    def test_invalid_or_missing_measurement_is_not_a_zero(self):
        for value in ("", "NaN", "Infinity", "-1", "not-a-number"):
            self.assertIsNone(mail.measurement({"consumption_kwh": value}))
        self.assertEqual(mail.measurement({"consumption_kwh": "0"}), 0)

    def test_tls_established_before_authentication(self):
        smtp = MagicMock()
        server = smtp.return_value.__enter__.return_value = Mock()
        server.send_message.return_value = {}
        message = mail.build_message("missing", "sender@example.com", "recipient@example.com")
        with patch.object(mail.smtplib, "SMTP", smtp):
            mail.send_message(message, "smtp.example.com", 587, "smtp-user", "secret-password")
        names = [call[0] for call in server.method_calls]
        self.assertLess(names.index("starttls"), names.index("login"))
        server.send_message.assert_called_once_with(message)

    def test_implicit_tls_on_port_465(self):
        smtp = MagicMock()
        server = smtp.return_value.__enter__.return_value = Mock()
        server.send_message.return_value = {}
        message = mail.build_message("missing", "sender@example.com", "recipient@example.com")
        with patch.object(mail.smtplib, "SMTP_SSL", smtp), patch.object(mail.smtplib, "SMTP") as plain:
            mail.send_message(message, "smtp.example.com", 465, "smtp-user", "secret-password")
        plain.assert_not_called()
        server.starttls.assert_not_called()
        server.login.assert_called_once_with("smtp-user", "secret-password")

    def test_missing_settings_do_not_send(self):
        with patch.dict(mail.os.environ, {}, clear=True), patch.object(mail, "send_message") as send, \
                contextlib.redirect_stderr(io.StringIO()) as log:
            self.assertEqual(mail.main([]), 1)
        self.assertIn("EMAIL_TO", log.getvalue())
        send.assert_not_called()

    def test_main_passes_trigger_price_and_location(self):
        environment = dict(EMAIL_TO="recipient@example.com", EMAIL_FROM="sender@example.com", SMTP_HOST="smtp.example.com",
                           SMTP_USERNAME="smtp-user", SMTP_PASSWORD="secret-password", WORKFLOW_STATUS="success",
                           GITHUB_EVENT_NAME="workflow_dispatch", ENERGY_PRICE_HUF_PER_KWH="36.2",
                           WEATHER_LATITUDE="47.5", WEATHER_LONGITUDE="19.04")
        with patch.dict(mail.os.environ, environment, clear=True), patch.object(mail, "build_message") as build, \
                patch.object(mail, "send_message"), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(mail.main([]), 0)
        build.assert_called_once_with(Path("output"), "sender@example.com", "recipient@example.com", "success",
                                      "workflow_dispatch", Decimal("36.2"), (47.5, 19.04))

    def test_smtp_failures_never_log_credentials(self):
        environment = dict(EMAIL_TO="recipient@example.com", EMAIL_FROM="sender@example.com",
                           SMTP_HOST="smtp.example.com", SMTP_USERNAME="smtp-user", SMTP_PASSWORD="secret-password")
        with patch.dict(mail.os.environ, environment, clear=True), \
                patch.object(mail, "send_message", side_effect=mail.smtplib.SMTPAuthenticationError(535, b"secret-password")), \
                contextlib.redirect_stderr(io.StringIO()) as log:
            self.assertEqual(mail.main([]), 1)
        self.assertNotIn("secret-password", log.getvalue())


if __name__ == "__main__":
    unittest.main()
