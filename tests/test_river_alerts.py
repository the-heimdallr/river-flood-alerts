import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import river_alerts as ra  # noqa: E402

ROW = """<tr>
<th data-label="Puerto:">FORMOSA</th>
<td data-label="Río:">PARAGUAY</td>
<td data-label="Ultimo Registro:" class="warning">{level}</td>
<td data-label="Variacion">{change}</td>
<td data-label="Periodo">3</td>
<td data-label="Fecha Hora:"><b>{time}</b></td>
<td data-label="Estado:">EVACUACION CRECE</td>
<td data-label="Alerta:">7.80</td>
<td data-label="Evacuación:">8.30</td>
</tr>"""

CAP = """<?xml version="1.0"?>
<alert xmlns="urn:oasis:names:tc:emergency:cap:1.2"><info>
<event>Tormentas</event><severity>Moderate</severity>
<onset>2026-12-28T15:00:00-03:00</onset><expires>{expires}</expires>
<description>Tormentas fuertes.</description><instruction>Evitá salir.</instruction>
<area><areaDesc></areaDesc><polygon>-26,-58.5 -26,-57.9 -26.5,-57.9 -26.5,-58.5 -26,-58.5</polygon></area>
</info></alert>"""


def page(level="10.39", change="0.03", time="28/DEC/26 - 1800"):
    return "<table>" + ROW.format(level=level, change=change, time=time) + "</table>"


CFG = {"ports": ["FORMOSA"], "rise_alert_cm": 5, "level_alert": 10.5, "lat": None, "lon": None}


class TestRiver(unittest.TestCase):
    def test_parse_table(self):
        g = ra.parse_pna_table(page())["FORMOSA"]
        self.assertEqual(g["level"], 10.39)
        self.assertEqual(g["evacuation"], 8.30)
        self.assertEqual(g["status"], "EVACUACION CRECE")

    def test_parse_datetime(self):
        d = ra.parse_pna_datetime("28/DEC/26 - 1800")
        self.assertEqual((d.year, d.month, d.day, d.hour), (2026, 12, 28, 18))
        self.assertIsNone(ra.parse_pna_datetime("bad"))

    def test_reports_each_reading_once(self):
        state = {}
        self.assertEqual(len(ra.check_river(state, CFG, page())), 1)
        self.assertEqual(ra.check_river(state, CFG, page()), [])
        self.assertEqual(len(ra.check_river(state, CFG, page("10.42", "0.03", "28/DEC/26 - 2100"))), 1)

    def test_fast_rise_and_threshold_warnings(self):
        state = {}
        ra.check_river(state, CFG, page())
        msg = ra.check_river(state, CFG, page("10.51", "0.12", "28/DEC/26 - 2100"))[0]
        self.assertIn("subió +12 cm", msg)
        self.assertIn("10.50 m", msg)

    def test_change_over_24h(self):
        hist = [["2026-12-27T18:00:00-03:00", 10.20], ["2026-12-28T18:00:00-03:00", 10.39]]
        now = datetime.fromisoformat("2026-12-28T18:00:00-03:00")
        self.assertEqual(ra.change_over(hist, 24, now), 0.19)
        self.assertIsNone(ra.change_over(hist[1:], 24, now))

    def test_missing_port_warns(self):
        cfg = dict(CFG, ports=["CLORINDA"])
        self.assertIn("No encontré", ra.check_river({}, cfg, page())[0])


RIOALERT = ('<meta name="description" content="Hoy 9,60 m (28/12 18:00, Prefectura), subiendo. '
            'Alerta 5,35 m · evacuación 6,00 m. INA: 9,91 m para el 29/12. Histórico y fuentes en RíoAlert AI." />'
            '<h1>Altura del río Paraguay en Pilcomayo</h1>')


class TestRioAlert(unittest.TestCase):
    def test_parse_rioalert(self):
        g = ra.parse_rioalert(RIOALERT, datetime(2026, 12, 28, tzinfo=ra.TZ_AR))
        self.assertEqual(g["level"], 9.60)
        self.assertEqual(g["evacuation"], 6.00)
        self.assertEqual(g["time"], "28/DEC/26 - 1800")
        self.assertEqual(g["forecast"], "9.91 m para el 29/12")
        self.assertEqual(g["river"], "Paraguay")

    def test_year_rollover(self):
        g = ra.parse_rioalert(RIOALERT, datetime(2027, 1, 2, tzinfo=ra.TZ_AR))
        self.assertTrue(g["time"].endswith("/26 - 1800"))

    def test_unparseable_page(self):
        self.assertIsNone(ra.parse_rioalert("<html></html>", datetime(2026, 12, 28, tzinfo=ra.TZ_AR)))


class TestSmn(unittest.TestCase):
    now = datetime(2026, 12, 28, 22, 0, tzinfo=timezone.utc)

    def test_point_in_polygon(self):
        poly = ra.parse_polygon("-26,-58.5 -26,-57.9 -26.5,-57.9 -26.5,-58.5")
        self.assertTrue(ra.point_in_polygon(-26.18, -58.17, poly))
        self.assertFalse(ra.point_in_polygon(-34.6, -58.4, poly))

    def test_cap_links_from_rss_and_html(self):
        url = "https://ssl.smn.gob.ar/feeds/CAP/xml_generados/CAP_20261229084500_Viento_Patagonia_alertas_alertas_{}.xml"
        rss = f"<rss><channel><item><link>{url.format(1)}</link></item><item><link>{url.format(2)}</link></item></channel></rss>"
        page = f'<!DOCTYPE html><html><body><a href="{url.format(1)}">1</a> <a href="{url.format(2)}">2</a> {url.format(1)}</body>'
        self.assertEqual(ra.cap_links(rss), [url.format(1), url.format(2)])
        self.assertEqual(ra.cap_links(page), [url.format(1), url.format(2)])
        self.assertEqual(ra.cap_links("<html>error</html>"), [])

    def test_fetch_retries_transient_errors_only(self):
        import io
        import urllib.error
        from unittest import mock
        calls = []

        def fake(codes):
            def urlopen(req, timeout):
                calls.append(1)
                code = codes.pop(0)
                if code != 200:
                    raise urllib.error.HTTPError(req.full_url, code, "x", {}, None)
                return io.BytesIO(b"ok")
            return urlopen
        with mock.patch.object(ra.time, "sleep"), mock.patch.object(ra.urllib.request, "urlopen", fake([503, 429, 200])):
            self.assertEqual(ra.fetch("https://example.invalid"), b"ok")
        self.assertEqual(len(calls), 3)
        calls.clear()
        with mock.patch.object(ra.time, "sleep"), mock.patch.object(ra.urllib.request, "urlopen", fake([404])):
            with self.assertRaises(urllib.error.HTTPError):
                ra.fetch("https://example.invalid")
        self.assertEqual(len(calls), 1)

    def test_cap_matches_current_alert(self):
        w = ra.cap_matches(CAP.format(expires="2026-12-29T14:59:59-03:00").encode(), -26.18, -58.17, self.now)
        self.assertEqual(w["event"], "Tormentas")
        self.assertIn("naranja", ra.smn_message(w))

    def test_cap_ignores_expired_or_outside(self):
        xml = CAP.format(expires="2026-12-28T10:00:00-03:00").encode()
        self.assertIsNone(ra.cap_matches(xml, -26.18, -58.17, self.now))
        xml = CAP.format(expires="2026-12-29T14:59:59-03:00").encode()
        self.assertIsNone(ra.cap_matches(xml, -34.6, -58.4, self.now))


if __name__ == "__main__":
    unittest.main()
