#!/usr/bin/env python3
"""Descarga el PVPC 2.0TD (indicador ESIOS 1001) de hoy y mañana y genera pvpc.json.

El JSON respeta la estructura que espera la app Flutter (EsiosResponseModel):
    {"indicator": {"id": 1001, "name": "...", "values": [
        {"value": 123.4, "datetime": "...+01:00", "datetime_utc": "...Z",
         "geo_id": 8741, "geo_name": "Península"}, ...]},
     "meta": {...}}

Solo se publican días COMPLETOS: 24 franjas, 23 (cambio de primavera) o
25 (cambio de otoño). Solo usa la librería estándar de Python.

Variables de entorno:
    ESIOS_TOKEN      (obligatoria) token personal de ESIOS; nunca se imprime.
    ESIOS_BASE_URL   (opcional) por defecto https://api.esios.ree.es
    PVPC_NOW         (opcional, tests) instante "actual" ISO-8601 con offset.

Además actualiza el histórico (history_daily.json / history_12m.json, ver history.py)
sin que un fallo ahí impida publicar los precios.

Códigos de salida: 0 OK · 1 datos no disponibles tras los reintentos · 2 error fatal.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import history  # noqa: E402  (mismo directorio: scripts/)

MADRID = ZoneInfo("Europe/Madrid")
INDICATOR_ID = 1001
PENINSULA_GEO_ID = 8741
PENINSULA_GEO_NAME = "Península"
HTTP_TIMEOUT_SECONDS = 30
HTTP_INNER_RETRIES = 3


class FatalError(Exception):
    """Error que no merece reintento (token inválido, petición rechazada…)."""


class TransientError(Exception):
    """Error temporal (red, 5xx, JSON ilegible): se reintenta."""


def log(message: str) -> None:
    print(message, flush=True)


def base_url() -> str:
    return os.environ.get("ESIOS_BASE_URL", "https://api.esios.ree.es").rstrip("/")


def now_madrid() -> datetime:
    override = os.environ.get("PVPC_NOW")
    if override:
        return datetime.fromisoformat(override).astimezone(MADRID)
    return datetime.now(MADRID)


def day_start(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=MADRID)


expected_hours = history.expected_hours  # misma lógica 23/24/25 h


def fetch_esios(start: datetime, end_exclusive: datetime, token: str) -> dict:
    params = [
        ("start_date", start.isoformat(timespec="seconds")),
        ("end_date", (end_exclusive - timedelta(seconds=1)).isoformat(timespec="seconds")),
        ("geo_ids[]", str(PENINSULA_GEO_ID)),
        ("time_trunc", "hour"),
    ]
    url = f"{base_url()}/indicators/{INDICATOR_ID}?{urllib.parse.urlencode(params)}"
    headers = {
        "Accept": "application/json; application/vnd.esios-api-v1+json",
        "Content-Type": "application/json",
        "x-api-key": token,
        "User-Agent": "pvpc-al-minuto-fetcher/1.0",
    }

    last_error: Exception | None = None
    for attempt in range(1, HTTP_INNER_RETRIES + 1):
        try:
            request = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            if error.code in (400, 401, 403, 404):
                raise FatalError(f"ESIOS rechazó la petición (HTTP {error.code}).") from error
            last_error = error
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as error:
            last_error = error
        if attempt < HTTP_INNER_RETRIES:
            time.sleep(5 * attempt)
    raise TransientError(f"ESIOS no respondió correctamente: {last_error!r}")


def parse_instant_utc(value: dict) -> datetime:
    raw = value.get("datetime_utc")
    if raw:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    raw = value.get("datetime")
    if raw:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("datetime sin zona horaria explícita")
        return parsed.astimezone(timezone.utc)
    raise ValueError("valor sin datetime_utc ni datetime")


def group_by_madrid_day(payload: dict) -> dict[date, list[tuple[datetime, float]]]:
    """Península → una franja por hora UTC (promedio si hay sub-horaria) → día de Madrid."""
    sums: dict[int, float] = defaultdict(float)
    counts: dict[int, int] = defaultdict(int)
    for value in payload["indicator"]["values"]:
        geo = value.get("geo_id")
        if geo is not None and geo != PENINSULA_GEO_ID:
            continue
        hour = int(parse_instant_utc(value).timestamp() // 3600)
        sums[hour] += float(value["value"])
        counts[hour] += 1

    days: dict[date, list[tuple[datetime, float]]] = defaultdict(list)
    for hour in sorted(sums):
        instant = datetime.fromtimestamp(hour * 3600, tz=timezone.utc)
        days[instant.astimezone(MADRID).date()].append((instant, sums[hour] / counts[hour]))
    return dict(days)


def complete_days(days: dict[date, list[tuple[datetime, float]]]) -> dict[date, list[tuple[datetime, float]]]:
    return {d: v for d, v in days.items() if len(v) == expected_hours(d)}


def build_output(days: dict[date, list[tuple[datetime, float]]], indicator_name: str, generated_at: datetime) -> dict:
    values = []
    for day in sorted(days):
        for instant, price in days[day]:
            values.append(
                {
                    "value": round(price, 6),
                    "datetime": instant.astimezone(MADRID).isoformat(timespec="milliseconds"),
                    "datetime_utc": instant.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                    "geo_id": PENINSULA_GEO_ID,
                    "geo_name": PENINSULA_GEO_NAME,
                }
            )
    return {
        "indicator": {"id": INDICATOR_ID, "name": indicator_name, "values": values},
        "meta": {
            "generated_at": generated_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "timezone": "Europe/Madrid",
            "days": [d.isoformat() for d in sorted(days)],
            "hours_per_day": {d.isoformat(): len(days[d]) for d in sorted(days)},
        },
    }


def write_json(path: str, data: dict) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    temp = f"{path}.tmp"
    with open(temp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))
    os.replace(temp, path)


def set_output(name: str, value: str) -> None:
    """Expone un valor al workflow (GITHUB_OUTPUT). Fuera de Actions no hace nada."""
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"{name}={value}\n")


def tomorrow_already_published(path: str, today: date) -> bool:
    """¿El pvpc.json ya publicado incluye el día de mañana COMPLETO?"""
    tomorrow = today + timedelta(days=1)
    meta = history.load_json(path).get("meta")
    hours = meta.get("hours_per_day") if isinstance(meta, dict) else None
    return isinstance(hours, dict) and hours.get(tomorrow.isoformat()) == expected_hours(tomorrow)


def fetch_range_days(start: date, end: date, token: str) -> dict:
    """Días COMPLETOS de [start, end] (inclusive), pidiendo a ESIOS en bloques de 31 días."""
    result: dict = {}
    chunk_start = start
    while chunk_start <= end:
        chunk_end = min(chunk_start + timedelta(days=30), end)
        try:
            payload = fetch_esios(day_start(chunk_start), day_start(chunk_end + timedelta(days=1)), token)
            for day, values in complete_days(group_by_madrid_day(payload)).items():
                if chunk_start <= day <= chunk_end:
                    result[day] = values
        except (TransientError, KeyError, ValueError, TypeError) as error:
            log(f"Histórico: bloque {chunk_start} → {chunk_end} no disponible ({error})")
        chunk_start = chunk_end + timedelta(days=1)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", default="site/pvpc.json")
    parser.add_argument("--require-tomorrow", action="store_true",
                        help="reintenta hasta que los precios de mañana estén publicados")
    parser.add_argument("--skip-history", action="store_true",
                        help="no actualizar history_daily.json / history_12m.json")
    parser.add_argument("--skip-if-published", action="store_true",
                        help="con --require-tomorrow: si pvpc.json ya incluye mañana, termina sin pedir nada")
    parser.add_argument("--max-attempts", type=int, default=int(os.environ.get("MAX_ATTEMPTS", "20")))
    parser.add_argument("--retry-seconds", type=int, default=int(os.environ.get("RETRY_SECONDS", "180")))
    args = parser.parse_args(argv)

    token = os.environ.get("ESIOS_TOKEN", "").strip()
    if not token:
        log("ERROR: falta la variable de entorno ESIOS_TOKEN.")
        return 2

    if (
        args.skip_if_published
        and args.require_tomorrow
        and tomorrow_already_published(args.output, now_madrid().date())
    ):
        log("Los precios de mañana ya están publicados: no hay nada que hacer.")
        set_output("published", "false")
        return 0

    indicator_name = "Término de facturación de energía activa del PVPC 2.0TD"
    for attempt in range(1, args.max_attempts + 1):
        now = now_madrid()
        today = now.date()
        tomorrow = today + timedelta(days=1)
        try:
            payload = fetch_esios(day_start(today), day_start(tomorrow + timedelta(days=1)), token)
            indicator_name = payload["indicator"].get("name") or indicator_name
            days = complete_days(group_by_madrid_day(payload))
        except FatalError as error:
            log(f"ERROR fatal: {error}")
            return 2
        except (TransientError, KeyError, ValueError, TypeError) as error:
            log(f"Intento {attempt}/{args.max_attempts}: {error}")
            days = {}

        available = {d: v for d, v in days.items() if d >= today}
        has_today = today in available
        has_tomorrow = tomorrow in available
        log(
            f"Intento {attempt}/{args.max_attempts}: hoy={'sí' if has_today else 'no'}, "
            f"mañana={'sí' if has_tomorrow else 'no'}"
        )

        if has_today and (has_tomorrow or not args.require_tomorrow):
            output = build_output({d: v for d, v in available.items() if d in (today, tomorrow)},
                                  indicator_name, now)
            write_json(args.output, output)
            log(f"OK: {args.output} -> {output['meta']['hours_per_day']}")
            set_output("published", "true")
            if not args.skip_history:
                try:
                    history.update_history(
                        os.path.dirname(os.path.abspath(args.output)),
                        today,
                        {d: v for d, v in available.items() if d <= today},
                        lambda start, end: fetch_range_days(start, end, token),
                        now,
                    )
                except Exception as error:  # el histórico nunca debe impedir publicar los precios
                    log(f"AVISO: no se pudo actualizar el histórico: {error!r}")
            return 0

        if attempt < args.max_attempts:
            log(f"Reintento en {args.retry_seconds} s…")
            time.sleep(args.retry_seconds)

    log("ERROR: los datos requeridos no están disponibles tras los reintentos.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
