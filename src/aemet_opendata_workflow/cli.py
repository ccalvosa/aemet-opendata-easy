from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .client import AemetClient, AemetError
from .io import write_json
from .workflows import (
    clean_historical_precipitation,
    get_or_download_stations,
    historical_daily,
    historical_hourly,
    parse_date,
    today_tmax_tmin,
    utc_today,
)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    needs_client = args.command in {"stations", "historical", "hourly", "today"}
    api_key = args.api_key or os.environ.get("AEMET_API_KEY")
    if needs_client and not api_key:
        parser.error("Falta API key: usa --api-key o exporta AEMET_API_KEY")

    client = None
    if needs_client:
        client = AemetClient(
            api_key=api_key or "",
            timeout=args.timeout,
            retries=args.retries,
            sleep=args.sleep,
        )

    try:
        if args.command == "stations":
            assert client is not None
            stations = get_or_download_stations(client, args.out, overwrite=args.overwrite)
            write_json(args.out, stations, overwrite=True)
            print(f"Estaciones: {len(stations)} -> {args.out}")
            return 0

        if args.command == "historical":
            assert client is not None
            summary = historical_daily(
                client=client,
                out_dir=args.out,
                start=parse_date(args.start),
                end=parse_date(args.end),
                station_ids=args.station,
                overwrite=args.overwrite,
            )
            print(
                "Historico completado: "
                f"{summary.stations} estaciones, "
                f"{summary.rows_written} filas, "
                f"{summary.files_written} ficheros escritos, "
                f"{summary.files_skipped} ficheros saltados."
            )
            return 0

        if args.command == "hourly":
            assert client is not None
            summary = historical_hourly(
                client=client,
                out_dir=args.out,
                station_ids=args.station,
                overwrite=args.overwrite,
            )
            print(
                "Horario completado: "
                f"{summary.stations} estaciones, "
                f"{summary.downloaded} descargadas ({summary.rows} filas), "
                f"{summary.empty} sin datos, "
                f"{summary.skipped} saltadas, "
                f"{summary.failed} con error."
            )
            return 1 if summary.failed else 0

        if args.command == "today":
            assert client is not None
            target_date = parse_date(args.date) if args.date else utc_today()
            summary = today_tmax_tmin(
                client=client,
                out_dir=args.out,
                target_date=target_date,
                station_ids=args.station,
                overwrite=args.overwrite,
            )
            print(
                "Diario completado: "
                f"{summary.stations} estaciones, "
                f"{summary.rows_written} filas -> {args.out}"
            )
            return 0

        if args.command == "clean":
            summary = clean_historical_precipitation(
                out_dir=args.out,
                station_ids=args.station,
                overwrite=args.overwrite,
            )
            print(
                "Limpieza completada: "
                f"{summary.files_checked} ficheros revisados, "
                f"{summary.files_cleaned} ficheros modificados, "
                f"{summary.values_replaced} valores de precipitacion normalizados a 0,0, "
                f"{summary.files_skipped} ficheros saltados."
            )
            return 0
    except AemetError as exc:
        print(f"ERROR AEMET: {exc}", file=sys.stderr)
        return 2

    parser.error("Comando no reconocido")
    return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="aemet-opendata",
        description="Workflows para observaciones diarias de AEMET OpenData.",
    )
    parser.add_argument("--api-key", help="API key de AEMET. Alternativa: AEMET_API_KEY.")
    parser.add_argument("--timeout", type=int, default=60, help="Timeout HTTP en segundos.")
    parser.add_argument("--retries", type=int, default=8, help="Reintentos por peticion HTTP.")
    parser.add_argument("--sleep", type=float, default=1.0, help="Pausa entre peticiones HTTP.")

    subparsers = parser.add_subparsers(dest="command", required=True)

    stations = subparsers.add_parser("stations", help="Descarga el inventario de estaciones.")
    _add_runtime_args(stations)
    stations.add_argument("--out", type=Path, default=Path("data/stations/stations.json"))
    stations.add_argument("--overwrite", action="store_true")

    historical = subparsers.add_parser("historical", help="Descarga climatologia diaria historica.")
    _add_runtime_args(historical)
    historical.add_argument("--start", default="1900-01-01")
    historical.add_argument("--end", default="2025-12-31")
    historical.add_argument("--out", type=Path, default=Path("data/historical"))
    historical.add_argument("--station", action="append", help="Indicativo de estacion. Repetible.")
    historical.add_argument("--overwrite", action="store_true")

    hourly = subparsers.add_parser(
        "hourly",
        help="Descarga el historico horario completo (BNDC) de cada estacion.",
    )
    _add_runtime_args(hourly)
    hourly.add_argument("--out", type=Path, default=Path("data/hourly"))
    hourly.add_argument("--station", action="append", help="Indicativo de estacion. Repetible.")
    hourly.add_argument(
        "--overwrite",
        action="store_true",
        help="Vuelve a descargar aunque exista marcador (actualiza el historico).",
    )

    today = subparsers.add_parser("today", help="Descarga TMAX/TMIN de una fecha para todas las estaciones.")
    _add_runtime_args(today)
    today.add_argument("--date", help="Fecha YYYY-MM-DD. Por defecto: hoy (UTC).")
    today.add_argument("--out", type=Path, default=Path("data/daily"))
    today.add_argument("--station", action="append", help="Indicativo de estacion. Repetible.")
    today.set_defaults(overwrite=True)
    today.add_argument("--overwrite", dest="overwrite", action="store_true")
    today.add_argument("--no-overwrite", dest="overwrite", action="store_false")

    clean = subparsers.add_parser("clean", help="Limpia los CSV historicos ya descargados.")
    clean.add_argument("--out", type=Path, default=Path("data/historical"))
    clean.add_argument("--station", action="append", help="Indicativo de estacion. Repetible.")
    clean.add_argument("--overwrite", action="store_true", help="Repite la limpieza aunque exista marcador.")

    return parser


def _add_runtime_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--timeout", type=int, default=argparse.SUPPRESS, help="Timeout HTTP en segundos.")
    parser.add_argument("--retries", type=int, default=argparse.SUPPRESS, help="Reintentos por peticion HTTP.")
    parser.add_argument("--sleep", type=float, default=argparse.SUPPRESS, help="Pausa entre peticiones HTTP.")


if __name__ == "__main__":
    raise SystemExit(main())
