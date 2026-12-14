#!/usr/bin/env python3
"""Acumulación incremental del histórico PVPC para la app.

Genera dos ficheros estáticos junto a pvpc.json (todos los importes en €/MWh):

history_daily.json  → últimos 90 días CON detalle horario (vistas 24 h, 7 y 30 días)
    {"meta": {...}, "days": [{"date", "hours", "avg", "min", "max",
                              "min_at", "max_at", "hourly": [...]}]}

history_12m.json    → últimos 365 días PREAGREGADOS (vista 12 meses, sin 8.760 puntos)
    {"meta": {...}, "daily":   [{"date", "hours", "avg", "min", "max", "min_at", "max_at"}],
                    "weekly":  [{"start", "end", "days", "hours", "avg", "min", "max",
                                 "min_date", "max_date"}],
                    "monthly": [{"month", "start", "end", "days", ...}]}

Cada ejecución solo pide a ESIOS los días que faltan (la primera vez, todo el rango;
después, nada), deduplica por fecha y conserva únicamente días COMPLETOS (23/24/25 h).
"""
from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta, timezone
from typing import Callable
from zoneinfo import ZoneInfo

MADRID = ZoneInfo("Europe/Madrid")
DAILY_FILE = "history_daily.json"
SUMMARY_FILE = "history_12m.json"
DAILY_RETENTION_DAYS = 90
SUMMARY_RETENTION_DAYS = 365

HourlyValues = list  # list[tuple[datetime, float]] ordenado por instante UTC


def log(message: str) -> None:
    print(message, flush=True)


def day_start(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=MADRID)


def expected_hours(day: date) -> int:
    """23, 24 o 25. La resta se hace en UTC (entre datetimes con la misma zona,
    Python restaría la hora de pared e ignoraría el cambio de hora)."""
    start = day_start(day).astimezone(timezone.utc)
    end = day_start(day + timedelta(days=1)).astimezone(timezone.utc)
    return int((end - start).total_seconds() // 3600)


def summarize_day(day: date, hourly: HourlyValues) -> dict:
    """Resumen de un día completo, con su detalle horario."""
    prices = [round(price, 2) for _, price in hourly]
    min_index = prices.index(min(prices))
    max_index = prices.index(max(prices))

    def clock(index: int) -> str:
        return hourly[index][0].astimezone(MADRID).strftime("%H:%M")

    return {
        "date": day.isoformat(),
        "hours": len(prices),
        "avg": round(sum(price for _, price in hourly) / len(hourly), 2),
        "min": prices[min_index],
        "max": prices[max_index],
        "min_at": clock(min_index),
        "max_at": clock(max_index),
        "hourly": prices,
    }


def _strip_hourly(day: dict) -> dict:
    return {k: v for k, v in day.items() if k != "hourly"}


def _valid_summary(entry: object) -> bool:
    try:
        d = date.fromisoformat(entry["date"])  # type: ignore[index]
        return (
            entry["hours"] == expected_hours(d)  # type: ignore[index]
            and all(isinstance(entry[k], (int, float)) for k in ("avg", "min", "max"))  # type: ignore[index]
        )
    except (KeyError, TypeError, ValueError):
        return False


def _valid_hourly(entry: object) -> bool:
    return _valid_summary(entry) and isinstance(entry.get("hourly"), list) and len(entry["hourly"]) == entry["hours"]  # type: ignore[union-attr]


def load_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_json(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    temp = f"{path}.tmp"
    with open(temp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))
    os.replace(temp, path)


def aggregate(rows: list[dict]) -> dict:
    """Media ponderada por horas, mínimo y máximo (con su fecha) de varios días."""
    hours = sum(r["hours"] for r in rows)
    avg = sum(r["avg"] * r["hours"] for r in rows) / hours
    min_row, max_row = rows[0], rows[0]
    for row in rows:
        if row["min"] < min_row["min"]:
            min_row = row
        if row["max"] > max_row["max"]:
            max_row = row
    return {
        "start": rows[0]["date"],
        "end": rows[-1]["date"],
        "days": len(rows),
        "hours": hours,
        "avg": round(avg, 2),
        "min": min_row["min"],
        "max": max_row["max"],
        "min_date": min_row["date"],
        "max_date": max_row["date"],
    }


def build_weekly(summaries: list[dict]) -> list[dict]:
    """Semanas de lunes a domingo (la primera y la última pueden ser parciales)."""
    groups: dict[str, list[dict]] = {}
    for row in summaries:
        d = date.fromisoformat(row["date"])
        monday = (d - timedelta(days=d.weekday())).isoformat()
        groups.setdefault(monday, []).append(row)
    return [{"week": key, **aggregate(rows)} for key, rows in sorted(groups.items())]


def build_monthly(summaries: list[dict]) -> list[dict]:
    groups: dict[str, list[dict]] = {}
    for row in summaries:
        groups.setdefault(row["date"][:7], []).append(row)
    return [{"month": key, **aggregate(rows)} for key, rows in sorted(groups.items())]


def update_history(
    out_dir: str,
    today: date,
    prefetched: dict,
    fetch_days: Callable[[date, date], dict],
    generated_at: datetime | None = None,
) -> dict:
    """Actualiza ambos ficheros de histórico.

    prefetched: días ya descargados en esta ejecución {date: HourlyValues}.
    fetch_days(start, end): descarga {date: HourlyValues} del rango [start, end].
    Devuelve un pequeño resumen para el log.
    """
    daily_path = os.path.join(out_dir, DAILY_FILE)
    summary_path = os.path.join(out_dir, SUMMARY_FILE)

    hourly_days = {
        d["date"]: d for d in load_json(daily_path).get("days", []) if _valid_hourly(d)
    }
    summaries = {
        d["date"]: _strip_hourly(d)
        for d in load_json(summary_path).get("daily", [])
        if _valid_summary(d)
    }

    window_start = today - timedelta(days=SUMMARY_RETENTION_DAYS - 1)
    hourly_start = today - timedelta(days=DAILY_RETENTION_DAYS - 1)

    def ingest(day: date, values: HourlyValues) -> None:
        if not (window_start <= day <= today) or len(values) != expected_hours(day):
            return
        full = summarize_day(day, values)
        summaries[full["date"]] = _strip_hourly(full)
        if day >= hourly_start:
            hourly_days[full["date"]] = full

    for day, values in prefetched.items():
        ingest(day, values)

    missing: list[date] = []
    cursor = window_start
    while cursor <= today:
        key = cursor.isoformat()
        if key not in summaries or (cursor >= hourly_start and key not in hourly_days):
            missing.append(cursor)
        cursor += timedelta(days=1)

    requested = 0
    if missing:
        requested = len(missing)
        log(f"Histórico: faltan {requested} días; descargando {missing[0]} → {missing[-1]}")
        wanted = set(missing)
        for day, values in fetch_days(missing[0], missing[-1]).items():
            if day in wanted:
                ingest(day, values)

    # Retención
    for key in [k for k in summaries if not (window_start.isoformat() <= k <= today.isoformat())]:
        del summaries[key]
    for key in [k for k in hourly_days if not (hourly_start.isoformat() <= k <= today.isoformat())]:
        del hourly_days[key]

    stamp = (generated_at or datetime.now(timezone.utc)).astimezone(timezone.utc)
    generated = stamp.strftime("%Y-%m-%dT%H:%M:%SZ")
    ordered_days = [hourly_days[k] for k in sorted(hourly_days)]
    ordered_summaries = [summaries[k] for k in sorted(summaries)]

    def meta(rows: list[dict]) -> dict:
        return {
            "generated_at": generated,
            "unit": "EUR/MWh",
            "timezone": "Europe/Madrid",
            "days": len(rows),
            "first": rows[0]["date"] if rows else None,
            "last": rows[-1]["date"] if rows else None,
        }

    write_json(daily_path, {"meta": meta(ordered_days), "days": ordered_days})
    write_json(
        summary_path,
        {
            "meta": meta(ordered_summaries),
            "daily": ordered_summaries,
            "weekly": build_weekly(ordered_summaries),
            "monthly": build_monthly(ordered_summaries),
        },
    )
    log(f"Histórico: {len(ordered_days)} días con detalle horario, {len(ordered_summaries)} días resumidos")
    return {"requested_days": requested, "hourly_days": len(ordered_days), "summary_days": len(ordered_summaries)}
