import http.client
import io
import re
import shutil
import threading
import unittest
from datetime import date, timedelta
from http.server import ThreadingHTTPServer

from PIL import Image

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
        self.assertNotIn("cid:", page)
        self.assertNotIn(dashboard.BANNER, page)
        self.assertIn("Adatok lekérve:", page)
        self.assertIn("letölthető CSV", page)
        self.assertNotIn("CSV-melléklet", page)
        csv_response, csv_body = self.request("/energy_daily.csv")
        self.assertEqual(csv_response.status, 200)
        self.assertTrue(csv_body.decode("utf-8-sig").startswith("date;consumption_kwh"))

    def test_pictures_are_high_resolution_and_open_in_a_zoom_view(self):
        self.board.refresh()
        page = self.request("/")[1].decode("utf-8")
        sources = sorted(set(re.findall(r'src="(/img/\w+\.png\?v=\d+)"', page)))
        self.assertGreaterEqual(len(sources), 3)
        for source in sources:
            key = source.split("/")[2].split(".")[0]
            self.assertIn(f'href="#zoom-{key}"', page)
            self.assertIn(f'id="zoom-{key}"', page)
            response, body = self.request(source)
            self.assertEqual(response.status, 200)
            self.assertEqual(response.getheader("Content-Type"), "image/png")
            self.assertGreaterEqual(Image.open(io.BytesIO(body)).width, 2800)
        self.assertIn(".zoom:target", page)
        self.assertEqual(self.request("/img/missing.png")[0].status, 404)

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

    def test_manual_refresh_is_rate_limited(self):
        self.board.attempted = dashboard.time.monotonic()
        response, _ = self.request("/refresh", method="POST")
        self.assertEqual(response.status, 303)
        self.assertFalse(self.board.refreshing)


if __name__ == "__main__":
    unittest.main()
