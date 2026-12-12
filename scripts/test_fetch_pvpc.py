#!/usr/bin/env python3
"""Tests de fetch_pvpc.py contra un servidor ESIOS simulado (sin red ni token reales).

Ejecutar:  python scripts/test_fetch_pvpc.py
"""
import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fetch_pvpc as fp  # noqa: E402

FAR_FUTURE = datetime(2100, 1, 1, tzinfo=timezone.utc)


class MockEsios(BaseHTTPRequestHandler):
    max_end = FAR_FUTURE      # última marca disponible (exclusiva)
    step_minutes = 60         # 15 para simular resolución cuartihoraria
    status = 200              # 401 para simular token inválido
    calls = 0
    on_call = None            # hook opcional: función(calls)
    last_headers = None

    def log_message(self, *args):
        pass

    def do_GET(self):
        cls = type(self)
        cls.calls += 1
        cls.last_headers = self.headers  # búsqueda insensible a mayúsculas
        if cls.on_call:
            cls.on_call(cls.calls)
        if cls.status != 200:
            self.send_response(cls.status)
            self.end_headers()
            return

        query = parse_qs(urlparse(self.path).query)
        start = datetime.fromisoformat(query["start_date"][0]).astimezone(timezone.utc)
        end = datetime.fromisoformat(query["end_date"][0]).astimezone(timezone.utc)
        values = []
        t, index = start, 0
        while t <= end and t < cls.max_end:
            local = t.astimezone(fp.MADRID)
            base = {
                "datetime": local.isoformat(timespec="milliseconds"),
                "datetime_utc": t.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            }
            values.append({**base, "value": 100.0 + index, "geo_id": 8741, "geo_name": "Península"})
            values.append({**base, "value": 999.0, "geo_id": 8742, "geo_name": "Canarias"})
            t += timedelta(minutes=cls.step_minutes)
            index += 1
        body = json.dumps({"indicator": {"id": 1001, "name": "PVPC 2.0TD", "values": values}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)


class FetchPvpcTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), MockEsios)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        os.environ["ESIOS_BASE_URL"] = f"http://127.0.0.1:{cls.server.server_port}"
        os.environ["ESIOS_TOKEN"] = "token-de-prueba"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        MockEsios.max_end = FAR_FUTURE
        MockEsios.step_minutes = 60
        MockEsios.status = 200
        MockEsios.calls = 0
        MockEsios.on_call = None
        self.tmp = tempfile.TemporaryDirectory()
        self.out = os.path.join(self.tmp.name, "site", "pvpc.json")

    def tearDown(self):
        os.environ.pop("PVPC_NOW", None)
        self.tmp.cleanup()

    def run_main(self, now_iso, *extra):
        os.environ["PVPC_NOW"] = now_iso
        return fp.main(["--output", self.out, "--max-attempts", "3", "--retry-seconds", "0", *extra])

    def read(self):
        with open(self.out, encoding="utf-8") as handle:
            return json.load(handle)

    def test_dia_estandar_24h_hoy_y_manana(self):
        self.assertEqual(self.run_main("2026-12-10T20:30:00+01:00", "--require-tomorrow"), 0)
        data = self.read()
        values = data["indicator"]["values"]
        self.assertEqual(len(values), 48)
        self.assertEqual(data["meta"]["days"], ["2026-12-10", "2026-12-11"])
        self.assertEqual(values[0]["datetime_utc"], "2026-12-09T23:00:00.000Z")
        self.assertEqual(values[0]["datetime"], "2026-12-10T00:00:00.000+01:00")
        self.assertEqual({v["geo_id"] for v in values}, {8741})  # Canarias descartada
        self.assertEqual(values[0]["value"], 100.0)

    def test_cambio_de_hora_primavera_23h(self):
        self.assertEqual(self.run_main("2027-03-27T20:30:00+01:00", "--require-tomorrow"), 0)
        hours = self.read()["meta"]["hours_per_day"]
        self.assertEqual(hours, {"2027-03-27": 24, "2027-03-28": 23})

    def test_cambio_de_hora_otono_25h(self):
        self.assertEqual(self.run_main("2026-10-24T20:30:00+02:00", "--require-tomorrow"), 0)
        hours = self.read()["meta"]["hours_per_day"]
        self.assertEqual(hours, {"2026-10-24": 24, "2026-10-25": 25})

    def test_expected_hours(self):
        from datetime import date
        self.assertEqual(fp.expected_hours(date(2026, 12, 10)), 24)
        self.assertEqual(fp.expected_hours(date(2027, 3, 28)), 23)
        self.assertEqual(fp.expected_hours(date(2026, 10, 25)), 25)

    def test_reintenta_hasta_que_manana_esta_publicado(self):
        tomorrow_start = fp.day_start(datetime(2026, 12, 11).date()).astimezone(timezone.utc)
        MockEsios.max_end = tomorrow_start  # solo hoy publicado

        def publish_tomorrow(calls):
            if calls >= 2:
                MockEsios.max_end = FAR_FUTURE

        MockEsios.on_call = publish_tomorrow
        self.assertEqual(self.run_main("2026-12-10T20:30:00+01:00", "--require-tomorrow"), 0)
        self.assertGreaterEqual(MockEsios.calls, 2)
        self.assertEqual(self.read()["meta"]["days"], ["2026-12-10", "2026-12-11"])

    def test_falla_si_manana_nunca_llega_y_no_escribe_fichero(self):
        MockEsios.max_end = fp.day_start(datetime(2026, 12, 11).date()).astimezone(timezone.utc)
        self.assertEqual(self.run_main("2026-12-10T20:30:00+01:00", "--require-tomorrow"), 1)
        self.assertFalse(os.path.exists(self.out))
        self.assertEqual(MockEsios.calls, 3)

    def test_sin_require_tomorrow_publica_solo_hoy(self):
        MockEsios.max_end = fp.day_start(datetime(2026, 12, 11).date()).astimezone(timezone.utc)
        self.assertEqual(self.run_main("2026-12-10T08:00:00+01:00"), 0)
        self.assertEqual(self.read()["meta"]["days"], ["2026-12-10"])

    def test_resolucion_cuartihoraria_se_agrega_a_horas(self):
        MockEsios.step_minutes = 15
        self.assertEqual(self.run_main("2026-12-10T20:30:00+01:00", "--require-tomorrow"), 0)
        self.assertEqual(self.read()["meta"]["hours_per_day"], {"2026-12-10": 24, "2026-12-11": 24})

    def test_token_invalido_es_fatal_y_no_reintenta(self):
        MockEsios.status = 401
        self.assertEqual(self.run_main("2026-12-10T20:30:00+01:00", "--require-tomorrow"), 2)
        self.assertEqual(MockEsios.calls, 1)
        self.assertFalse(os.path.exists(self.out))

    def test_envia_el_token_solo_en_cabecera(self):
        self.run_main("2026-12-10T20:30:00+01:00", "--require-tomorrow")
        self.assertEqual(MockEsios.last_headers.get("x-api-key"), "token-de-prueba")
        with open(self.out, encoding="utf-8") as handle:
            self.assertNotIn("token-de-prueba", handle.read())

    def test_sin_token_falla(self):
        saved = os.environ.pop("ESIOS_TOKEN")
        try:
            self.assertEqual(self.run_main("2026-12-10T20:30:00+01:00"), 2)
        finally:
            os.environ["ESIOS_TOKEN"] = saved


if __name__ == "__main__":
    unittest.main(verbosity=2)
