import base64
import http.client
import shutil
import threading
import unittest
from datetime import date, timedelta
from http.server import ThreadingHTTPServer

import dashboard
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
        self.board = dashboard.Dashboard({"DASHBOARD_PASSWORD": "titok"}, fetch=fake_fetch())
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.handler_for(self.board))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close(),
                                 shutil.rmtree(self.board.workdir, ignore_errors=True)))

    def request(self, path, method="GET", password="titok"):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        headers = {"Authorization": "Basic " + base64.b64encode(f"aux:{password}".encode()).decode()} if password else {}
        connection.request(method, path, headers=headers)
        response = connection.getresponse()
        body = response.read()
        connection.close()
        return response, body

    def test_health_check_needs_no_password_but_report_does(self):
        self.assertEqual(self.request("/healthz", password=None)[0].status, 200)
        response, _ = self.request("/", password=None)
        self.assertEqual(response.status, 401)
        self.assertIn("Basic", response.getheader("WWW-Authenticate"))
        self.assertEqual(self.request("/", password="rossz")[0].status, 401)

    def test_without_password_setting_nothing_is_served(self):
        self.board.password = ""
        self.assertEqual(self.request("/", password="")[0].status, 503)

    def test_report_is_self_contained_with_inline_images_and_csv(self):
        self.board.refresh()
        response, body = self.request("/")
        page = body.decode("utf-8")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("Cache-Control"), "no-store")
        self.assertIn("frame-ancestors 'none'", response.getheader("Content-Security-Policy"))
        self.assertNotIn("cid:", page)
        self.assertNotIn(dashboard.BANNER, page)
        self.assertGreaterEqual(page.count('src="data:image/png;base64,'), 4)
        self.assertIn("Adatok lekérve:", page)
        self.assertIn("letölthető CSV", page)
        self.assertNotIn("CSV-melléklet", page)
        csv_response, csv_body = self.request("/energy_daily.csv")
        self.assertEqual(csv_response.status, 200)
        self.assertTrue(csv_body.decode("utf-8-sig").startswith("date;consumption_kwh"))

    def test_first_visit_shows_loading_page_and_starts_fetch(self):
        started = []
        self.board.start_refresh = lambda manual=False: started.append(manual)
        response, body = self.request("/")
        self.assertEqual(response.status, 200)
        self.assertIn("lekérése folyamatban", body.decode("utf-8"))
        self.assertEqual(started, [False])

    def test_failed_fetch_keeps_previous_data(self):
        self.board.refresh()
        good = self.board.page
        self.board.fetch = fake_fetch(code=1)
        self.board.refresh()
        self.assertIs(self.board.page, good)
        self.assertIn("sikertelen", self.request("/")[1].decode("utf-8"))

    def test_manual_refresh_is_rate_limited(self):
        self.board.attempted = dashboard.time.monotonic()
        response, _ = self.request("/refresh", method="POST")
        self.assertEqual(response.status, 303)
        self.assertFalse(self.board.refreshing)
        self.assertEqual(self.request("/refresh", method="POST", password=None)[0].status, 401)


if __name__ == "__main__":
    unittest.main()
