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


def price_at(instant: datetime) -> float:
    """Precio simulado: depende solo de la hora absoluta (determinista entre peticiones)."""
    return 100.0 + int(instant.timestamp() // 3600) % 50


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
        t = start
        while t <= end and t < cls.max_end:
            local = t.astimezone(fp.MADRID)
            base = {
                "datetime": local.isoformat(timespec="milliseconds"),
                "datetime_utc": t.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            }
            values.append({**base, "value": price_at(t), "geo_id": 8741, "geo_name": "Península"})
            values.append({**base, "value": 999.0, "geo_id": 8742, "geo_name": "Canarias"})
            t += timedelta(minutes=cls.step_minutes)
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
        self.gh_output = os.path.join(self.tmp.name, "github_output")
        os.environ["GITHUB_OUTPUT"] = self.gh_output

    def tearDown(self):
        os.environ.pop("PVPC_NOW", None)
        os.environ.pop("GITHUB_OUTPUT", None)
        self.tmp.cleanup()

    def run_main(self, now_iso, *extra, history=False):
        os.environ["PVPC_NOW"] = now_iso
        flags = [] if history else ["--skip-history"]
        return fp.main(["--output", self.out, "--max-attempts", "3", "--retry-seconds", "0", *flags, *extra])

    def read_site(self, name):
        with open(os.path.join(os.path.dirname(self.out), name), encoding="utf-8") as handle:
            return json.load(handle)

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
        first_instant = datetime(2026, 12, 9, 23, tzinfo=timezone.utc)
        self.assertEqual(values[0]["value"], price_at(first_instant))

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

    # ------------------------------------------- cron: no repetir lo ya publicado

    def read_outputs(self):
        try:
            with open(self.gh_output, encoding="utf-8") as handle:
                return [line.strip() for line in handle if line.strip()]
        except OSError:
            return []

    def test_skip_if_published_no_hace_peticiones_si_manana_ya_esta(self):
        self.assertEqual(self.run_main("2026-12-10T20:10:00+01:00", "--require-tomorrow"), 0)
        calls = MockEsios.calls
        self.assertEqual(self.read_outputs(), ["published=true"])

        # Otro disparo del cron más tarde: no debe pedir nada ni republicar.
        code = self.run_main("2026-12-10T20:25:00+01:00", "--require-tomorrow", "--skip-if-published")

        self.assertEqual(code, 0)
        self.assertEqual(MockEsios.calls, calls)
        self.assertEqual(self.read_outputs(), ["published=true", "published=false"])

    def test_skip_if_published_descarga_si_aun_falta_manana(self):
        # Solo "hoy" publicado (como el pvpc.json de la víspera).
        MockEsios.max_end = fp.day_start(datetime(2026, 12, 11).date()).astimezone(timezone.utc)
        self.assertEqual(self.run_main("2026-12-10T08:00:00+01:00"), 0)
        self.assertEqual(self.read()["meta"]["days"], ["2026-12-10"])
        calls = MockEsios.calls

        # Llega la publicación de mañana.
        MockEsios.max_end = FAR_FUTURE
        code = self.run_main("2026-12-10T20:20:00+01:00", "--require-tomorrow", "--skip-if-published")

        self.assertEqual(code, 0)
        self.assertGreater(MockEsios.calls, calls)
        self.assertEqual(self.read()["meta"]["days"], ["2026-12-10", "2026-12-11"])
        self.assertEqual(self.read_outputs()[-1], "published=true")

    def test_skip_if_published_se_ignora_sin_require_tomorrow(self):
        self.assertEqual(self.run_main("2026-12-10T20:10:00+01:00", "--require-tomorrow"), 0)
        calls = MockEsios.calls

        self.assertEqual(self.run_main("2026-12-10T20:25:00+01:00", "--skip-if-published"), 0)

        self.assertGreater(MockEsios.calls, calls)  # la ejecución matinal no se salta

    def test_un_pvpc_json_ajeno_o_corrupto_no_se_considera_publicado(self):
        os.makedirs(os.path.dirname(self.out), exist_ok=True)
        with open(self.out, "w", encoding="utf-8") as handle:
            handle.write("{no es json")

        self.assertEqual(
            self.run_main("2026-12-10T20:20:00+01:00", "--require-tomorrow", "--skip-if-published"), 0)

        self.assertGreater(MockEsios.calls, 0)
        self.assertEqual(self.read()["meta"]["days"], ["2026-12-10", "2026-12-11"])

    def test_la_espera_entre_reintentos_es_corta_por_defecto(self):
        import argparse
        captured = {}

        original = argparse.ArgumentParser.parse_args

        def spy(self_, argv=None, namespace=None):
            ns = original(self_, argv, namespace)
            captured["attempts"] = ns.max_attempts
            captured["retry"] = ns.retry_seconds
            return ns

        env_backup = {k: os.environ.pop(k, None) for k in ("MAX_ATTEMPTS", "RETRY_SECONDS")}
        try:
            argparse.ArgumentParser.parse_args = spy
            os.environ["PVPC_NOW"] = "2026-12-10T20:30:00+01:00"
            fp.main(["--output", self.out, "--skip-history"])
        finally:
            argparse.ArgumentParser.parse_args = original
            for k, v in env_backup.items():
                if v is not None:
                    os.environ[k] = v

        self.assertEqual(captured["retry"], 180)
        self.assertEqual(captured["attempts"], 20)

    # ------------------------------------------------------------ histórico

    def test_historico_90_dias_con_detalle_y_365_resumidos(self):
        self.assertEqual(
            self.run_main("2026-12-10T20:30:00+01:00", "--require-tomorrow", history=True), 0)

        daily = self.read_site("history_daily.json")
        days = daily["days"]
        self.assertEqual(len(days), 90)
        self.assertEqual((days[0]["date"], days[-1]["date"]), ("2026-09-12", "2026-12-10"))
        self.assertEqual(daily["meta"]["unit"], "EUR/MWh")

        oct25 = next(d for d in days if d["date"] == "2026-10-25")
        self.assertEqual(oct25["hours"], 25)
        self.assertEqual(len(oct25["hourly"]), 25)

        for day in days:
            self.assertEqual(len(day["hourly"]), day["hours"], day["date"])
            self.assertEqual(day["min"], min(day["hourly"]))
            self.assertEqual(day["max"], max(day["hourly"]))
            self.assertAlmostEqual(day["avg"], sum(day["hourly"]) / day["hours"], delta=0.01)

        summary = self.read_site("history_12m.json")
        self.assertEqual(len(summary["daily"]), 365)
        self.assertEqual(summary["daily"][0]["date"], "2025-12-11")
        self.assertTrue(all("hourly" not in d for d in summary["daily"]))
        mar29 = next(d for d in summary["daily"] if d["date"] == "2026-03-29")
        self.assertEqual(mar29["hours"], 23)

        monthly = summary["monthly"]
        self.assertEqual(monthly[-1]["month"], "2026-12")
        self.assertEqual(monthly[-1]["days"], 10)
        self.assertEqual(sum(m["days"] for m in monthly), 365)
        weekly = summary["weekly"]
        self.assertEqual(sum(w["days"] for w in weekly), 365)
        self.assertTrue(all(w["days"] <= 7 for w in weekly))
        self.assertEqual(weekly[-1]["week"], "2026-12-07")  # lunes de la semana del 10 dic

    def test_historico_incremental_no_repite_peticiones(self):
        self.run_main("2026-12-10T20:30:00+01:00", "--require-tomorrow", history=True)
        calls_after_first = MockEsios.calls
        self.assertGreater(calls_after_first, 2)  # primera vez: rellena el rango

        # Misma fecha: solo la petición principal.
        self.run_main("2026-12-10T20:40:00+01:00", "--require-tomorrow", history=True)
        self.assertEqual(MockEsios.calls, calls_after_first + 1)

        # Al día siguiente: hoy ya viene en la petición principal, nada que rellenar.
        self.run_main("2026-12-11T20:30:00+01:00", "--require-tomorrow", history=True)
        self.assertEqual(MockEsios.calls, calls_after_first + 2)

        days = self.read_site("history_daily.json")["days"]
        self.assertEqual((days[0]["date"], days[-1]["date"]), ("2026-09-13", "2026-12-11"))
        self.assertEqual(len(days), 90)
        dates = [d["date"] for d in days]
        self.assertEqual(len(dates), len(set(dates)))  # sin duplicados

    def test_historico_rellena_huecos(self):
        self.run_main("2026-12-10T20:30:00+01:00", "--require-tomorrow", history=True)
        calls = MockEsios.calls

        for name, key in (("history_daily.json", "days"), ("history_12m.json", "daily")):
            path = os.path.join(os.path.dirname(self.out), name)
            data = self.read_site(name)
            data[key] = [d for d in data[key] if d["date"] != "2026-12-05"]
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(data, handle)

        self.run_main("2026-12-10T20:30:00+01:00", "--require-tomorrow", history=True)

        self.assertEqual(MockEsios.calls, calls + 2)  # principal + un bloque para el hueco
        self.assertIn("2026-12-05", [d["date"] for d in self.read_site("history_daily.json")["days"]])
        self.assertIn("2026-12-05", [d["date"] for d in self.read_site("history_12m.json")["daily"]])

    def test_ficheros_corruptos_se_regeneran(self):
        site = os.path.dirname(self.out)
        os.makedirs(site, exist_ok=True)
        for name in ("history_daily.json", "history_12m.json"):
            with open(os.path.join(site, name), "w", encoding="utf-8") as handle:
                handle.write("{no es json")

        self.assertEqual(self.run_main("2026-12-10T20:30:00+01:00", history=True), 0)
        self.assertEqual(len(self.read_site("history_daily.json")["days"]), 90)

    def test_un_fallo_del_historico_no_impide_publicar_precios(self):
        from unittest import mock
        with mock.patch.object(fp.history, "update_history", side_effect=RuntimeError("boom")):
            self.assertEqual(self.run_main("2026-12-10T20:30:00+01:00", history=True), 0)
        self.assertTrue(os.path.exists(self.out))

    def test_sin_token_falla(self):
        saved = os.environ.pop("ESIOS_TOKEN")
        try:
            self.assertEqual(self.run_main("2026-12-10T20:30:00+01:00"), 2)
        finally:
            os.environ["ESIOS_TOKEN"] = saved


if __name__ == "__main__":
    unittest.main(verbosity=2)
