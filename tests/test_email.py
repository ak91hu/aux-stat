import contextlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from email.parser import BytesParser
from email.policy import default
from decimal import Decimal
from datetime import date, datetime, timedelta
from unittest.mock import MagicMock, Mock, patch
from zoneinfo import ZoneInfo

import send_energy_email as mail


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

    def test_report_has_daily_values_partial_and_missing_days_and_csv(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "20261001_120000"
            output.mkdir()
            (output / "summary.json").write_text(json.dumps({
                "outcome": "aux_energy_data_requires_app_comparison",
                "daily": {"known_consumption_kwh": "1.50", "days_with_data": 2,
                          "days_without_data": 1, "partial_days": 1}}), encoding="utf-8")
            csv_bytes = ("date;consumption_kwh;status;source;partial\n"
                         "2026-09-29;1.0;reported;month_report;False\n"
                         "2026-09-30;;no_data;day_report;False\n"
                         "2026-10-01;0.5;partial;day_report;True\n").encode("utf-8-sig")
            (output / "energy_daily.csv").write_bytes(csv_bytes)
            with patch.object(mail, "datetime", wraps=datetime) as clock:
                clock.now.return_value = datetime(2026, 10, 2, 14, 35, 27, tzinfo=ZoneInfo("Europe/Budapest"))
                message = mail.build_message(temp, "sender@example.com", "recipient@example.com",
                                             "https://github.com/test/actions/runs/1", "success")
                clock.now.assert_called_once_with(ZoneInfo("Europe/Budapest"))
        body = message.get_body(preferencelist=("plain",)).get_content()
        self.assertIn("1.50 kWh", body)
        self.assertIn("2026-09-30: ismeretlen (nincs adat)", body)
        self.assertIn("2026-10-01: 0.5 kWh (részleges)", body)
        self.assertIn("Napi medián: 1,00 kWh", body)
        self.assertNotIn("https://github.com", body)
        attachments = list(message.iter_attachments())
        self.assertEqual(len(attachments), 1)
        self.assertEqual(attachments[0].get_filename(), "energy_daily.csv")
        self.assertEqual(attachments[0].get_payload(decode=True), csv_bytes)
        parsed = BytesParser(policy=default).parsebytes(message.as_bytes())
        self.assertEqual(str(parsed["Subject"]), "AUX Aura energiariport • 2026-10-02 14:35:27 CEST • összesen: 1,50 kWh")
        html = parsed.get_body(preferencelist=("html",)).get_content()
        self.assertIn("1,50", html)
        self.assertIn("1,00", html)  # Average excludes the partial and missing day.
        self.assertIn("Napi medián", html)
        self.assertNotIn("https://github.com", html)
        self.assertNotIn("<a ", html)
        images = [part for part in parsed.walk() if part.get_content_type() == "image/png"]
        self.assertEqual({part.get_filename() for part in images}, {"aux-logo.png", "daily_consumption.png"})
        for part in images:
            self.assertIn("cid:" + part["Content-ID"][1:-1], html)
            self.assertEqual(part.get_content_disposition(), "inline")
            self.assertTrue(part.get_payload(decode=True).startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertIn("66,67%", html)
        self.assertIn("Legkisebb napi érték", html)
        self.assertIn("Aktuális hónap eddig: 0,50 kWh", body)
        self.assertIn("Utolsó 7 lezárt nap: 1,00 kWh (1/7 nap adata)", body)
        self.assertIn('alt="AUX"', html)
        self.assertIn('Heti fogyasztási trend', html)
        self.assertIn('Még nem összehasonlítható', html)
        self.assertIn('Még nem összehasonlítható', body)

    def test_missing_output_reports_unknown_not_zero(self):
        with tempfile.TemporaryDirectory() as temp:
            with patch.object(mail, "datetime", wraps=datetime) as clock:
                clock.now.return_value = datetime(2026, 12, 2, 14, 35, 27, tzinfo=ZoneInfo("Europe/Budapest"))
                message = mail.build_message(temp, "sender@example.com", "recipient@example.com", workflow_status="failure")
        self.assertEqual(str(message["Subject"]), "AUX Aura energiariport • 2026-12-02 14:35:27 CET • összesen: ismeretlen (nincs mérési eredmény)")
        body = message.get_body(preferencelist=("plain",)).get_content()
        self.assertIn("A fogyasztás ismeretlen", body)
        self.assertIn("failure", body)
        self.assertNotIn("összege: 0", body)
        self.assertEqual(list(message.iter_attachments()), [])
        images = [part for part in message.walk() if part.get_content_type() == "image/png"]
        self.assertEqual([part.get_filename() for part in images], ["aux-logo.png"])
        html = message.get_body(preferencelist=("html",)).get_content()
        self.assertIn("—%", html)
        self.assertIn("Hibás", html)
        self.assertIn("Napi medián: — kWh", body)

    def test_statistics_exclude_partial_missing_and_invalid_values_but_include_zero(self):
        rows = [{"consumption_kwh": value, "status": status} for value, status in (
            ("0", "reported"), ("1.2", "reported"), ("9", "reported"),
            ("100", "partial"), ("", "no_data"), ("NaN", "reported"),
            ("-1", "reported"), ("50", "query_error"))]
        stats = mail.daily_statistics(rows, date(2026, 10, 2))
        self.assertEqual((stats['average'], stats['median'], stats['peak'], stats['minimum']),
                         (Decimal("3.4"), Decimal("1.2"), Decimal("9"), Decimal("0")))
        self.assertEqual((stats['active_days'], stats['zero_days'], stats['missing_days'], stats['partial_days']),
                         (2, 1, 4, 1))
        rows.append({"consumption_kwh": "2.4", "status": "reported"})
        self.assertEqual(mail.daily_statistics(rows, date(2026, 10, 2))['median'], Decimal("1.8"))

    def test_statistics_without_complete_days_are_unknown(self):
        for rows in ([], [{"consumption_kwh": "1", "status": "partial"}],
                     [{"consumption_kwh": "", "status": "no_data"}]):
            with self.subTest(rows=rows):
                stats = mail.daily_statistics(rows, date(2026, 10, 2))
                for key in ('average', 'median', 'minimum', 'peak', 'weekly_total', 'weekly_change', 'monthly_total'):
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
        self.assertEqual(stats['minimum_date'], '2026-10-21')
        self.assertEqual(stats['peak_date'], '2026-10-28')
        for status in ('no_data', 'partial', 'query_error'):
            with self.subTest(status=status):
                rows[0]['status'] = status
                self.assertIsNone(mail.daily_statistics(rows, report_date)['weekly_change'])
        rows[0]['status'] = 'reported'
        for row in rows[:7]:
            row['consumption_kwh'] = '0'
        self.assertIsNone(mail.daily_statistics(rows, report_date)['weekly_change'])

    def test_weekly_trend_direction_zero_baseline_and_missing_days(self):
        report_date = date(2026, 11, 4)
        for current, previous, expected in (
                ('2', '1', '↑ Növekedés · +100,00% · +7,00 kWh'),
                ('1', '2', '↓ Csökkenés · −50,00% · −7,00 kWh'),
                ('1', '1', '→ Nincs változás · 0,00 kWh eltérés'),
                ('0', '0', '→ Nincs változás · 0,00 kWh eltérés'),
                ('1', '0', '↑ Növekedés · százalék nem számítható: az előző hét 0 kWh · +7,00 kWh'),
                ('0', '1', '↓ Csökkenés · −100,00% · −7,00 kWh')):
            with self.subTest(current=current, previous=previous):
                rows = [{'date': (report_date - timedelta(days=day)).isoformat(),
                         'consumption_kwh': current if day <= 7 else previous, 'status': 'reported'}
                        for day in range(14, 0, -1)]
                self.assertEqual(mail.weekly_trend(mail.daily_statistics(rows, report_date)), expected)
                for missing in (0, -1):
                    incomplete = rows[:]
                    incomplete[missing] = {**rows[missing], 'status': 'no_data'}
                    stats = mail.daily_statistics(incomplete, report_date)
                    self.assertIsNone(stats['weekly_difference'])
                    self.assertIn('Még nem összehasonlítható', mail.weekly_trend(stats))

    def test_weekly_trend_is_prominent_in_html_and_present_in_plain_email(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / '20261104_000000'
            output.mkdir()
            (output / 'summary.json').write_text(json.dumps({'daily': {'known_consumption_kwh': '21'}}), encoding='utf-8')
            csv = 'date;consumption_kwh;status\n' + ''.join(
                f'{date(2026, 11, 4) - timedelta(days=day)};{1 if day <= 7 else 2};reported\n'
                for day in range(14, 0, -1))
            (output / 'energy_daily.csv').write_text(csv, encoding='utf-8-sig')
            with patch.object(mail, 'datetime', wraps=datetime) as clock:
                clock.now.return_value = datetime(2026, 11, 4, tzinfo=ZoneInfo('Europe/Budapest'))
                message = mail.build_message(temp, 'sender@example.com', 'recipient@example.com')
        for kind in ('html', 'plain'):
            content = message.get_body(preferencelist=(kind,)).get_content()
            self.assertIn('↓ Csökkenés · −50,00% · −7,00 kWh', content)
            self.assertIn('Előző 7 nap', content)
            self.assertIn('14,00 kWh', content)
        html = message.get_body(preferencelist=('html',)).get_content()
        self.assertLess(html.index('Heti fogyasztási trend'), html.index('Fogyasztás számokban'))
        self.assertIn('2026.10.28. – 2026.11.03.', html)
        self.assertIn('2026.10.21. – 2026.10.27.', html)

    def test_calendar_boundaries_and_partial_today(self):
        for report_date in (date(2027, 1, 1), date(2026, 3, 29), date(2026, 10, 25), date(2028, 3, 1)):
            with self.subTest(report_date=report_date):
                rows = [{"date": (report_date - timedelta(days=day)).isoformat(),
                         "consumption_kwh": "1", "status": "reported"} for day in range(7, 0, -1)]
                rows.append({"date": report_date.isoformat(), "consumption_kwh": "100", "status": "partial"})
                stats = mail.daily_statistics(rows, report_date)
                self.assertEqual(stats['weekly_total'], 7)
                self.assertEqual(stats['average'], 1)
                self.assertEqual(stats['monthly_partial_days'], 1)
                self.assertEqual(stats['monthly_total'], 100 + min(7, report_date.day - 1))

    def test_zero_week_is_known_but_empty_week_is_unknown(self):
        rows = [{"date": "2026-11-03", "consumption_kwh": "0", "status": "reported"}]
        stats = mail.daily_statistics(rows, date(2026, 11, 4))
        self.assertEqual(stats['weekly_total'], 0)
        self.assertEqual(stats['monthly_total'], 0)
        self.assertEqual(stats['coverage'], 100)
        stats = mail.daily_statistics(rows, date(2026, 12, 4))
        self.assertIsNone(stats['weekly_total'])
        self.assertIsNone(stats['monthly_total'])

    def test_html_keeps_recent_rows_in_reverse_order(self):
        rows = [{"date": f"2026-10-{day:02}", "consumption_kwh": "1", "status": "reported"}
                for day in range(1, 32)]
        generated = datetime(2026, 11, 1, tzinfo=ZoneInfo("Europe/Budapest"))
        html = mail.html_report(rows, "31", mail.daily_statistics(rows, generated.date()),
                                None, "logo", "success", generated)
        table = html.split('<tbody>')[-1].split('</tbody>')[0]
        self.assertEqual(table.count('<tr>'), 14)
        self.assertLess(table.index('2026-10-31'), table.index('2026-10-18'))
        self.assertNotIn('2026-10-17', table)

    def test_html_escapes_values_and_rejects_unsafe_links(self):
        rows = [{"date": "<script>alert(1)</script>", "consumption_kwh": "0", "status": "reported"}]
        generated = datetime(2026, 10, 2, tzinfo=ZoneInfo("Europe/Budapest"))
        html = mail.html_report(rows, "0", mail.daily_statistics(rows, generated.date()),
                                None, "logo", "<script>", generated)
        self.assertNotIn("<script>", html)
        self.assertNotIn("javascript:", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("0,00", html)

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
