import base64
import contextlib
import hashlib
import http.client
import io
import json
import re
import shutil
import threading
import unittest
from datetime import date, timedelta
from decimal import Decimal
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import dashboard
import send_energy_email as mail
import weather_update
from test_email import daily_rows, write_output


def fake_fetch(code=0):
    def fetch(output):
        output.mkdir(parents=True)
        today = date.today()
        rows = daily_rows(today - timedelta(days=40), today - timedelta(days=1))
        write_output(output, rows, str(len(rows)), {today - timedelta(days=1): {9: "0.5", 10: "1.2"}})
        return code
    return fetch


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.board = dashboard.Dashboard({}, fetch=fake_fetch())
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.handler_for(self.board))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close(),
                                 shutil.rmtree(self.board.workdir, ignore_errors=True)))

    def request(self, path, method="GET"):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=30)
        connection.request(method, path)
        response = connection.getresponse()
        body = response.read()
        connection.close()
        return response, body

    def test_report_is_public_with_csv_and_security_headers(self):
        self.board.refresh()
        response, body = self.request("/")
        page = body.decode("utf-8")
        self.assertEqual(response.status, 200)
        self.assertIsNone(response.getheader("WWW-Authenticate"))
        self.assertEqual(response.getheader("Cache-Control"), "no-store")
        self.assertIn("frame-ancestors 'none'", response.getheader("Content-Security-Policy"))
        self.assertNotIn(dashboard.BANNER, page)
        self.assertIn("Adatok lekérve:", page)
        self.assertIn('href="/energy_daily.csv"', page)
        csv_response, csv_body = self.request("/energy_daily.csv")
        self.assertEqual(csv_response.status, 200)
        self.assertTrue(csv_body.decode("utf-8-sig").startswith("date;consumption_kwh"))

    def test_charts_are_drawn_from_embedded_data_without_any_picture(self):
        self.board.refresh()
        response, body = self.request("/")
        page = body.decode("utf-8")
        self.assertNotRegex(page, r"<img|<canvas|data:image|\.png")
        self.assertEqual(self.request("/img/chart.png")[0].status, 404)
        for key in ("steps", "daily", "weekdays", "list", "bands", "trend", "hours", "profile", "runtime", "dayparts", "months", "calendar"):
            self.assertIn(f'data-chart="{key}"', page)
            self.assertRegex(dashboard.SCRIPT, rf"\n    {key}: \{{")
        data = json.loads(re.search(r'<script type="application/json" id="data">(.*?)</script>', page)[1])
        self.assertEqual(len(data["days"]), 40)
        self.assertEqual(data["days"][-1], {"d": (date.today() - timedelta(days=1)).isoformat(), "v": 1, "s": "reported",
                                            "t": None, "e": None})
        self.assertEqual(data["hours"][0]["ranges"], "9:00–11:00")
        script = re.search(r"</script><script>(.*?)</script>", page, re.S)[1]
        digest = base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode("ascii")
        policy = response.getheader("Content-Security-Policy")
        self.assertIn(f"script-src 'sha256-{digest}'", policy)
        self.assertNotIn("img-src", policy)

    def test_missing_days_stay_unknown_and_break_the_running_total(self):
        rows = daily_rows(date(2026, 10, 1), date(2026, 11, 20), "2")
        rows[4] = {**rows[4], "consumption_kwh": "", "status": "no_data"}
        data = dashboard.chart_data(mail.daily_statistics(rows, date(2026, 11, 21)), None)
        self.assertEqual((data["days"][4]["v"], data["days"][4]["s"]), (None, "no_data"))
        self.assertEqual((data["pace"]["current"][-1], data["pace"]["previous"], data["pace"]["projection"]), (40, [], 60))
        rows[-1] = {**rows[-1], "consumption_kwh": "", "status": "no_data"}
        self.assertIsNone(dashboard.chart_data(mail.daily_statistics(rows, date(2026, 11, 21)), None)["pace"])

    def test_trend_needs_nearly_complete_30_days(self):
        rows = daily_rows(date(2026, 10, 1), date(2026, 11, 20), "2")
        trend = dashboard.chart_data(mail.daily_statistics(rows, date(2026, 11, 21)), None)["trend"]
        self.assertEqual((len(trend), trend[0], trend[-1]["d"]), (22, {"d": "2026-10-30", "v": 2}, "2026-11-20"))
        for index in range(6):
            rows[index] = {**rows[index], "consumption_kwh": "", "status": "no_data"}
        trend = dashboard.chart_data(mail.daily_statistics(rows, date(2026, 11, 21)), None)["trend"]
        self.assertEqual((trend[0]["v"], trend[-1]["v"]), (None, 2))
        self.assertEqual(dashboard.chart_data(mail.daily_statistics(rows[-20:], date(2026, 11, 21)), None)["trend"], [])

    def test_further_statistics_are_in_the_page_without_script(self):
        rows = daily_rows(date(2026, 9, 16), date(2026, 11, 20), "2")
        page = dashboard.page_html(mail.daily_statistics(rows, date(2026, 11, 21)), None, None).split("<script")[0]
        self.assertIn('href="#statisztikak"', page)
        for label in ("30 napos átlag változása", "Hétvégi átlag", "Napok a napi keret felett"):
            self.assertIn(f"<span>{label}</span>", page)

    def test_page_without_measurements_reports_unknown(self):
        page = dashboard.page_html(mail.daily_statistics([], date(2026, 11, 21)), None, None)
        self.assertNotIn("data-chart=", page.split("<script")[0])
        self.assertIn("— <small>kWh", page)
        self.assertNotIn("0,00", page.split("<script")[0])

    def test_first_visit_shows_animated_loading_page_and_starts_fetch(self):
        started = []
        self.board.start_refresh = lambda manual=False: started.append(manual)
        response, body = self.request("/")
        page = body.decode("utf-8")
        self.assertEqual(response.status, 200)
        self.assertIn("letöltése folyamatban", page)
        self.assertIn("@keyframes", page)
        self.assertIn('http-equiv="refresh"', page)
        self.assertEqual(started, [False])

    def test_failed_fetch_keeps_previous_data(self):
        self.board.refresh()
        good = self.board.page
        self.board.fetch = fake_fetch(code=1)
        self.board.refresh()
        self.assertIs(self.board.page, good)
        self.assertIn("sikertelen", self.request("/")[1].decode("utf-8"))

    def test_failed_weather_keeps_previous_temperatures_and_names_the_cause(self):
        self.board.location = (47.5, 19.04)
        today = date.today()
        temperatures = {today + timedelta(days=offset): Decimal(offset % 9) for offset in range(-91, 7)}
        with patch.object(mail, "fetch_temperatures", side_effect=OSError("offline")):
            self.board.refresh()
            page = self.request("/")[1].decode("utf-8")
            self.assertIn("nem frissíthetők (OSError); az időjárási diagramok hiányoznak.", page)
            self.assertNotIn("Open-Meteo.com (CC", page)
        with patch.object(mail, "fetch_temperatures", return_value=temperatures):
            self.board.refresh()
            page = self.request("/")[1].decode("utf-8")
            self.assertNotIn("nem frissíthetők", page)
            self.assertIn("Open-Meteo.com (CC", page)
        with patch.object(mail, "fetch_temperatures", side_effect=OSError("offline")):
            self.board.refresh()
            page = self.request("/")[1].decode("utf-8")
            self.assertNotIn("nem frissíthetők", page)
            self.assertIn("Open-Meteo.com (CC", page)
            del self.board.temperatures[max(temperatures)]
            self.board.refresh()
            page = self.request("/")[1].decode("utf-8")
            self.assertIn("nem frissíthetők (OSError); a korábbi hőmérsékletek látszanak.", page)
            self.assertIn("Open-Meteo.com (CC", page)

    def test_temperatures_of_the_daily_workflow_replace_a_rejected_request(self):
        location = {"WEATHER_LATITUDE": "47.5", "WEATHER_LONGITUDE": "19.04"}
        fetched = lambda latitude, longitude, first, last, timezone: {
            first + timedelta(days=offset): Decimal(offset % 9) / 2 for offset in range((last - first).days + 1)}
        with patch.object(mail, "fetch_temperatures", side_effect=fetched), patch.dict("os.environ", location), \
                contextlib.redirect_stdout(io.StringIO()) as printed:
            self.assertEqual(weather_update.main(), 0)
        self.board = dashboard.Dashboard({**location, "WEATHER_TEMPERATURES": printed.getvalue()}, fetch=fake_fetch())
        self.addCleanup(shutil.rmtree, self.board.workdir, True)
        self.assertEqual(len(self.board.temperatures), 100)
        with patch.object(mail, "fetch_temperatures", side_effect=OSError("offline")):
            self.board.refresh()
        self.assertIn("Open-Meteo.com (CC", self.board.page)
        self.assertNotIn("nem frissíthetők", self.board.banner())
        for value in ("x", "[1]", '{"2026-12-31": "x"}', '{"x": "1"}'):
            with self.subTest(value=value), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(dashboard.provided_temperatures({"WEATHER_TEMPERATURES": value}), {})

    def test_weather_update_fails_without_printing_temperatures(self):
        location = {"WEATHER_LATITUDE": "47.5", "WEATHER_LONGITUDE": "19.04"}
        with patch.object(mail, "fetch_temperatures", side_effect=OSError("offline")), \
                contextlib.redirect_stdout(io.StringIO()) as printed, contextlib.redirect_stderr(io.StringIO()):
            for environment in (location, {"WEATHER_LATITUDE": "", "WEATHER_LONGITUDE": ""}):
                with patch.dict("os.environ", environment):
                    self.assertEqual(weather_update.main(), 1)
        self.assertEqual(printed.getvalue(), "")

    def test_manual_refresh_is_rate_limited(self):
        self.board.attempted = dashboard.time.monotonic()
        response, _ = self.request("/refresh", method="POST")
        self.assertEqual(response.status, 303)
        self.assertFalse(self.board.refreshing)


if __name__ == "__main__":
    unittest.main()
