from __future__ import annotations

import csv
import io
import os
import shutil
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from .client import AemetClient, AemetError
from .io import DAILY_COLUMNS, TMAX_TMIN_COLUMNS, read_json, write_csv, write_json, write_jsonl


# AEMET daily climatology arrives with a few days of delay and can be revised
# afterwards. Chunks ending within this many days of today are downloaded but
# not marked as done, so a later run fetches them again.
DAILY_SETTLE_DAYS = 15


def utc_today() -> date:
    return datetime.now(timezone.utc).date()


@dataclass(frozen=True)
class HourlySummary:
    stations: int = 0
    downloaded: int = 0
    empty: int = 0
    skipped: int = 0
    failed: int = 0
    rows: int = 0

    def add(self, **counts: int) -> "HourlySummary":
        values = {name: getattr(self, name) for name in self.__dataclass_fields__}
        for name, value in counts.items():
            values[name] += value
        return HourlySummary(**values)


@dataclass(frozen=True)
class DownloadSummary:
    stations: int = 0
    files_written: int = 0
    rows_written: int = 0
    files_skipped: int = 0

    def add(self, *, files_written: int = 0, rows_written: int = 0, files_skipped: int = 0) -> "DownloadSummary":
        return DownloadSummary(
            stations=self.stations,
            files_written=self.files_written + files_written,
            rows_written=self.rows_written + rows_written,
            files_skipped=self.files_skipped + files_skipped,
        )


@dataclass(frozen=True)
class CleanSummary:
    files_checked: int = 0
    files_cleaned: int = 0
    rows_checked: int = 0
    values_replaced: int = 0
    files_skipped: int = 0

    def add(
        self,
        *,
        files_checked: int = 0,
        files_cleaned: int = 0,
        rows_checked: int = 0,
        values_replaced: int = 0,
        files_skipped: int = 0,
    ) -> "CleanSummary":
        return CleanSummary(
            files_checked=self.files_checked + files_checked,
            files_cleaned=self.files_cleaned + files_cleaned,
            rows_checked=self.rows_checked + rows_checked,
            values_replaced=self.values_replaced + values_replaced,
            files_skipped=self.files_skipped + files_skipped,
        )


def parse_date(value: str) -> date:
    return datetime.strptime(value, "%Y-%m-%d").date()


def date_chunks_by_year(start: date, end: date) -> Iterable[tuple[date, date]]:
    year = start.year
    while year <= end.year:
        chunk_start = max(start, date(year, 1, 1))
        chunk_end = min(end, date(year, 12, 31))
        yield chunk_start, chunk_end
        year += 1


def date_chunks_by_semester(start: date, end: date) -> Iterable[tuple[date, date]]:
    current = start
    while current <= end:
        semester_end = date(current.year, 6, 30) if current.month <= 6 else date(current.year, 12, 31)
        chunk_end = min(end, semester_end)
        yield current, chunk_end
        current = chunk_end + timedelta(days=1)


def date_chunks_by_days(start: date, end: date, days: int) -> Iterable[tuple[date, date]]:
    current = start
    step = timedelta(days=days - 1)
    while current <= end:
        chunk_end = min(end, current + step)
        yield current, chunk_end
        current = chunk_end + timedelta(days=1)


def day_chunk_label(chunk_start: date, chunk_end: date) -> str:
    return f"{chunk_start:%Y%m%d}_{chunk_end:%Y%m%d}"


def chunk_label(chunk_start: date) -> str:
    half = "H1" if chunk_start.month <= 6 else "H2"
    return f"{chunk_start.year}{half}"


def get_or_download_stations(client: AemetClient, path: Path, overwrite: bool = False) -> list[dict[str, Any]]:
    if path.exists() and not overwrite:
        return read_json(path)
    stations = client.stations()
    write_json(path, stations, overwrite=True)
    return stations


def historical_daily(
    client: AemetClient,
    out_dir: Path,
    start: date,
    end: date,
    station_ids: list[str] | None = None,
    overwrite: bool = False,
) -> DownloadSummary:
    stations_path = out_dir / "stations.json"
    stations = get_or_download_stations(client, stations_path, overwrite=False)
    selected = _select_stations(stations, station_ids)

    if station_ids is None:
        return _historical_daily_all_stations(client, out_dir, start, end, selected, overwrite)

    summary = DownloadSummary(stations=len(selected))
    for station in selected:
        station_id = station["indicativo"]
        station_rows = 0
        for chunk_start, chunk_end in date_chunks_by_semester(start, end):
            label = chunk_label(chunk_start)
            done_path = _station_done_path(out_dir, station_id, label)
            if done_path.exists() and not overwrite:
                print(f"{station_id} {label}: ya existe, salto", flush=True)
                summary = summary.add(files_skipped=1)
                continue

            print(f"{station_id} {label}: descargando {chunk_start} a {chunk_end}", flush=True)
            rows = client.daily_values(station_id, chunk_start, chunk_end)
            rows = [_with_station_metadata(row, station) for row in rows]
            row_count = _write_station_chunk(out_dir, station_id, label, rows)
            _mark_done_if_settled(done_path, chunk_start, chunk_end, row_count)
            station_rows += row_count

            if row_count:
                print(f"{station_id} {label}: {row_count} filas", flush=True)
                summary = summary.add(files_written=3, rows_written=row_count)
            else:
                print(f"{station_id} {label}: sin datos, no escribo CSV/JSON vacios", flush=True)
                summary = summary.add(files_written=1)

        final_will_be_rewritten = _has_station_chunks(out_dir, station_id)
        final_rows = finalize_station(out_dir, station_id, cleanup=True, overwrite=True)
        if final_rows:
            clean_summary = clean_station_precipitation(
                out_dir,
                station_id,
                overwrite=overwrite or final_will_be_rewritten,
            )
            print(f"{station_id}: CSV final con {final_rows} filas", flush=True)
            if clean_summary.values_replaced:
                print(f"{station_id}: {clean_summary.values_replaced} valores de precipitacion normalizados a 0,0", flush=True)
            summary = summary.add(files_written=1)
        else:
            print(f"{station_id}: sin datos en el periodo completo, no creo CSV final", flush=True)

    return summary


def historical_hourly(
    client: AemetClient,
    out_dir: Path,
    station_ids: list[str] | None = None,
    overwrite: bool = False,
) -> HourlySummary:
    """Download the full hourly history (BNDC) of each station.

    One request per station: AEMET returns the whole record as a ZIP. The CSV
    is stored as served (``;`` separator, comma decimals, AEMET header) but
    re-encoded to UTF-8 with LF line endings, in ``csv/{indicativo}.csv``.
    """
    stations = get_or_download_stations(client, out_dir / "stations.json", overwrite=False)
    if station_ids:
        known = {station.get("indicativo") for station in stations}
        selected_ids = list(station_ids)
        for station_id in selected_ids:
            if station_id not in known:
                print(f"{station_id}: no esta en el inventario, lo intento igualmente", flush=True)
    else:
        selected_ids = [station["indicativo"] for station in stations]

    summary = HourlySummary(stations=len(selected_ids))
    total = len(selected_ids)
    for index, station_id in enumerate(selected_ids, start=1):
        prefix = f"[{index}/{total}] {station_id}"
        done_path = out_dir / "_done" / "hourly" / f"{station_id}.done"
        if done_path.exists() and not overwrite:
            print(f"{prefix}: ya existe, salto", flush=True)
            summary = summary.add(skipped=1)
            continue

        try:
            text = client.hourly_history_csv(station_id)
        except AemetError as exc:
            print(f"{prefix}: ERROR {exc}", flush=True)
            summary = summary.add(failed=1)
            continue

        csv_path = out_dir / "csv" / f"{station_id}.csv"
        info = _hourly_csv_info(text) if text else None
        if not info or not info["rows"]:
            _write_text_marker(done_path, f"rows=0,downloaded={_utc_now()}\n")
            print(f"{prefix}: sin datos horarios", flush=True)
            summary = summary.add(empty=1)
            continue

        _atomic_write_text(csv_path, text)
        _write_text_marker(
            done_path,
            f"rows={info['rows']},first={info['first']},last={info['last']},downloaded={_utc_now()}\n",
        )
        print(f"{prefix}: {info['rows']} filas, {info['first']} a {info['last']}", flush=True)
        summary = summary.add(downloaded=1, rows=info["rows"])

    return summary


def _hourly_csv_info(text: str) -> dict[str, Any]:
    reader = csv.reader(io.StringIO(text), delimiter=";")
    header = next(reader, None)
    if not header:
        return {"rows": 0}
    columns = [column.strip() for column in header]
    try:
        y, m, d, h = (columns.index(name) for name in ("Ao", "Mes", "Dia", "Hora"))
    except ValueError:
        # Unknown header: count rows only.
        return {"rows": sum(1 for row in reader if row), "first": "", "last": ""}

    rows = 0
    first = last = None
    for row in reader:
        if not row:
            continue
        rows += 1
        try:
            key = (int(row[y]), int(row[m]), int(row[d]), int(row[h]))
        except (ValueError, IndexError):
            continue
        if first is None or key < first:
            first = key
        if last is None or key > last:
            last = key

    def fmt(key: tuple[int, int, int, int] | None) -> str:
        return "" if key is None else f"{key[0]:04d}-{key[1]:02d}-{key[2]:02d}T{key[3]:02d}"

    return {"rows": rows, "first": fmt(first), "last": fmt(last)}


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(path.name + ".tmp")
    with tmp_path.open("w", encoding="utf-8", newline="") as handle:
        handle.write(text)
    os.replace(tmp_path, path)


def _write_text_marker(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def today_tmax_tmin(
    client: AemetClient,
    out_dir: Path,
    target_date: date,
    station_ids: list[str] | None = None,
    overwrite: bool = True,
) -> DownloadSummary:
    stations = get_or_download_stations(client, out_dir / "stations.json", overwrite=False)
    selected = _select_stations(stations, station_ids)
    metadata = {station["indicativo"]: station for station in selected}

    if target_date == utc_today():
        rows = _today_observation_rows(client, target_date, station_ids, metadata)
    elif station_ids is None:
        rows = client.daily_values_all_stations(target_date, target_date)
        rows = [_with_station_metadata(row, metadata.get(row.get("indicativo"), {})) for row in rows]
    else:
        rows = client.daily_values_for_stations(station_ids, target_date, target_date)
        rows = [_with_station_metadata(row, metadata.get(row.get("indicativo"), {})) for row in rows]

    slim_rows = [{column: row.get(column, "") for column in TMAX_TMIN_COLUMNS} for row in rows]
    raw_path = out_dir / "raw_jsonl" / f"aemet_daily_{target_date.isoformat()}.jsonl"
    csv_path = out_dir / "csv" / f"aemet_tmax_tmin_{target_date.isoformat()}.csv"
    raw_count = write_jsonl(raw_path, rows, overwrite=overwrite)
    write_csv(csv_path, slim_rows, columns=TMAX_TMIN_COLUMNS, overwrite=overwrite)
    return DownloadSummary(stations=len(selected), files_written=2, rows_written=raw_count)


def _today_observation_rows(
    client: AemetClient,
    target_date: date,
    station_ids: list[str] | None,
    metadata: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    if station_ids is None:
        rows = client.conventional_observations_all_stations()
    else:
        rows = []
        for station_id in station_ids:
            rows.extend(client.conventional_observations(station_id))

    normalized = []
    for row in rows:
        station_id = row.get("indicativo") or row.get("idema")
        if not station_id:
            continue
        normalized_row = _normalize_observation_row(row, target_date, metadata.get(station_id, {}))
        if normalized_row.get("fecha") == target_date.isoformat():
            normalized.append(normalized_row)
    return _aggregate_observation_rows(normalized)


def _normalize_observation_row(
    row: dict[str, Any],
    target_date: date,
    station: dict[str, Any],
) -> dict[str, Any]:
    normalized = dict(row)
    timestamp = str(row.get("fecha") or row.get("fint") or "")
    station_id = row.get("indicativo") or row.get("idema") or station.get("indicativo", "")

    normalized["fecha"] = timestamp[:10] if len(timestamp) >= 10 else target_date.isoformat()
    normalized["indicativo"] = station_id
    normalized["nombre"] = row.get("nombre") or row.get("ubi") or station.get("nombre", "")
    normalized["provincia"] = row.get("provincia") or station.get("provincia", "")
    normalized["altitud"] = row.get("altitud") or row.get("alt") or station.get("altitud", "")
    normalized["tmax"] = row.get("tmax") or row.get("tamax") or ""
    normalized["tmin"] = row.get("tmin") or row.get("tamin") or ""
    normalized.setdefault("horatmax", "")
    normalized.setdefault("horatmin", "")
    return normalized


def _aggregate_observation_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(str(row.get("indicativo", "")), []).append(row)

    aggregated = []
    for station_id, station_rows in sorted(grouped.items()):
        if not station_id:
            continue

        first = station_rows[0]
        daily = dict(first)
        max_row = _extreme_row(station_rows, ("tmax", "ta"), highest=True)
        min_row = _extreme_row(station_rows, ("tmin", "ta"), highest=False)

        if max_row is not None:
            daily["tmax"] = max_row.get("tmax") or max_row.get("ta") or ""
            daily["horatmax"] = _observation_hour(max_row.get("fint", ""))
        if min_row is not None:
            daily["tmin"] = min_row.get("tmin") or min_row.get("ta") or ""
            daily["horatmin"] = _observation_hour(min_row.get("fint", ""))

        aggregated.append(daily)
    return aggregated


def _extreme_row(
    rows: list[dict[str, Any]],
    keys: tuple[str, ...],
    *,
    highest: bool,
) -> dict[str, Any] | None:
    selected_row = None
    selected_value = None
    for row in rows:
        value = None
        for key in keys:
            value = _numeric_value(row.get(key))
            if value is not None:
                break
        if value is None:
            continue
        if selected_value is None or (value > selected_value if highest else value < selected_value):
            selected_value = value
            selected_row = row
    return selected_row


def _numeric_value(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(str(value).replace(",", "."))
    except ValueError:
        return None


def _observation_hour(value: Any) -> str:
    timestamp = str(value or "")
    if "T" not in timestamp:
        return ""
    return timestamp.split("T", 1)[1][:5]


def _historical_daily_all_stations(
    client: AemetClient,
    out_dir: Path,
    start: date,
    end: date,
    stations: list[dict[str, Any]],
    overwrite: bool,
) -> DownloadSummary:
    summary = DownloadSummary(stations=len(stations))
    metadata = {station["indicativo"]: station for station in stations}

    for chunk_start, chunk_end in date_chunks_by_days(start, end, 15):
        label = day_chunk_label(chunk_start, chunk_end)
        done_path = out_dir / "_done" / "all_stations" / f"{label}.done"
        if done_path.exists() and not overwrite:
            print(f"Todas las estaciones {label}: ya existe, salto", flush=True)
            summary = summary.add(files_skipped=1)
            continue

        print(f"Todas las estaciones {label}: descargando {chunk_start} a {chunk_end}", flush=True)
        rows = client.daily_values_all_stations(chunk_start, chunk_end)
        grouped: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            station_id = row.get("indicativo")
            if not station_id:
                continue
            grouped.setdefault(station_id, []).append(
                _with_station_metadata(row, metadata.get(station_id, {}))
            )

        rows_written = 0
        files_written = 1
        for station_id, station_rows in grouped.items():
            row_count = _write_station_chunk(out_dir, station_id, label, station_rows)
            rows_written += row_count
            files_written += 2

        _mark_done_if_settled(done_path, chunk_start, chunk_end, rows_written)
        print(f"Todas las estaciones {label}: {rows_written} filas", flush=True)
        summary = summary.add(files_written=files_written, rows_written=rows_written)

    final_files = 0
    final_rows = 0
    # Stations missing from the stored inventory (e.g. new ones) still get
    # their chunks merged instead of being left behind in _chunks/.
    station_ids_to_finalize = list(metadata)
    for chunk_dir in sorted((out_dir / "_chunks" / "csv").glob("*")):
        if chunk_dir.is_dir() and chunk_dir.name not in metadata:
            station_ids_to_finalize.append(chunk_dir.name)

    for station_id in station_ids_to_finalize:
        final_will_be_rewritten = _has_station_chunks(out_dir, station_id)
        row_count = finalize_station(out_dir, station_id, cleanup=True, overwrite=True)
        if row_count:
            clean_summary = clean_station_precipitation(
                out_dir,
                station_id,
                overwrite=overwrite or final_will_be_rewritten,
            )
            final_files += 1
            final_rows += row_count
            print(f"{station_id}: CSV final con {row_count} filas", flush=True)
            if clean_summary.values_replaced:
                print(f"{station_id}: {clean_summary.values_replaced} valores de precipitacion normalizados a 0,0", flush=True)
        else:
            print(f"{station_id}: sin datos en el periodo completo, no creo CSV final", flush=True)

    _remove_empty_dirs(out_dir / "_chunks")
    return summary.add(files_written=final_files, rows_written=0)


def clean_historical_precipitation(
    out_dir: Path,
    station_ids: list[str] | None = None,
    overwrite: bool = False,
) -> CleanSummary:
    csv_dir = out_dir / "csv"
    if station_ids:
        csv_paths = [csv_dir / f"{station_id}.csv" for station_id in station_ids]
    else:
        csv_paths = sorted(csv_dir.glob("*.csv"))

    summary = CleanSummary()
    for csv_path in csv_paths:
        station_id = csv_path.stem
        if not csv_path.exists():
            print(f"{station_id}: no existe CSV final, salto limpieza", flush=True)
            summary = summary.add(files_skipped=1)
            continue

        done_path = _clean_done_path(out_dir, station_id)
        if done_path.exists() and not overwrite:
            print(f"{station_id}: limpieza ya hecha, salto", flush=True)
            summary = summary.add(files_skipped=1)
            continue

        clean_summary = clean_station_precipitation(out_dir, station_id, overwrite=overwrite)
        summary = summary.add(
            files_checked=clean_summary.files_checked,
            files_cleaned=clean_summary.files_cleaned,
            rows_checked=clean_summary.rows_checked,
            values_replaced=clean_summary.values_replaced,
            files_skipped=clean_summary.files_skipped,
        )
        print(
            f"{station_id}: limpieza revisada, "
            f"{clean_summary.values_replaced} valores de precipitacion normalizados a 0,0",
            flush=True,
        )

    return summary


def clean_station_precipitation(out_dir: Path, station_id: str, overwrite: bool = False) -> CleanSummary:
    csv_path = out_dir / "csv" / f"{station_id}.csv"
    done_path = _clean_done_path(out_dir, station_id)
    if done_path.exists() and not overwrite:
        return CleanSummary(files_skipped=1)
    if not csv_path.exists():
        return CleanSummary(files_skipped=1)

    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = reader.fieldnames
        if not fieldnames:
            _mark_clean_done(done_path, 0, 0)
            return CleanSummary(files_checked=1)
        rows = list(reader)

    replaced = 0
    for row in rows:
        if row.get("prec", "").strip() in {"Ip", "0"}:
            row["prec"] = "0,0"
            replaced += 1

    if replaced:
        write_csv(csv_path, rows, columns=fieldnames, overwrite=True)

    _mark_clean_done(done_path, len(rows), replaced)
    return CleanSummary(
        files_checked=1,
        files_cleaned=1 if replaced else 0,
        rows_checked=len(rows),
        values_replaced=replaced,
    )


def finalize_station(out_dir: Path, station_id: str, cleanup: bool = True, overwrite: bool = True) -> int:
    chunk_dir = out_dir / "_chunks" / "csv" / station_id
    final_path = out_dir / "csv" / f"{station_id}.csv"
    chunk_paths = sorted(chunk_dir.glob(f"{station_id}_*.csv"))
    chunk_rows = _read_chunk_rows(chunk_paths)

    if not chunk_rows:
        if final_path.exists():
            if cleanup:
                _cleanup_station_chunks(out_dir, station_id)
            return _count_csv_rows(final_path)
        if cleanup:
            _cleanup_station_chunks(out_dir, station_id)
        return 0

    rows = _merge_station_rows(_read_csv_rows(final_path), chunk_rows)
    rows.sort(key=lambda row: row.get("fecha", ""))
    write_csv(final_path, rows, columns=DAILY_COLUMNS, overwrite=overwrite)
    if cleanup:
        _cleanup_station_chunks(out_dir, station_id)
    return len(rows)


def _has_station_chunks(out_dir: Path, station_id: str) -> bool:
    chunk_dir = out_dir / "_chunks" / "csv" / station_id
    return any(chunk_dir.glob(f"{station_id}_*.csv"))


def _count_csv_rows(path: Path) -> int:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return sum(1 for _ in csv.DictReader(handle))


def _write_station_chunk(out_dir: Path, station_id: str, label: str, rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0
    stem = f"{station_id}_{label}"
    raw_path = out_dir / "_chunks" / "raw_jsonl" / station_id / f"{stem}.jsonl"
    csv_path = out_dir / "_chunks" / "csv" / station_id / f"{stem}.csv"
    raw_count = write_jsonl(raw_path, rows, overwrite=True)
    write_csv(csv_path, rows, columns=DAILY_COLUMNS, overwrite=True)
    return raw_count


def _read_chunk_rows(chunk_paths: list[Path]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in chunk_paths:
        rows.extend(_read_csv_rows(path))
    return rows


def _read_csv_rows(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _merge_station_rows(existing_rows: list[dict[str, Any]], new_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for row in existing_rows:
        merged[_station_row_key(row)] = row
    for row in new_rows:
        merged[_station_row_key(row)] = row
    return list(merged.values())


def _station_row_key(row: dict[str, Any]) -> tuple[str, str]:
    return (str(row.get("indicativo", "")), str(row.get("fecha", "")))


def _cleanup_station_chunks(out_dir: Path, station_id: str) -> None:
    for kind in ("csv", "raw_jsonl"):
        station_dir = out_dir / "_chunks" / kind / station_id
        if station_dir.exists():
            shutil.rmtree(station_dir)


def _remove_empty_dirs(path: Path) -> None:
    if not path.exists():
        return
    for child in sorted(path.rglob("*"), reverse=True):
        if child.is_dir():
            try:
                child.rmdir()
            except OSError:
                pass
    try:
        path.rmdir()
    except OSError:
        pass


def _station_done_path(out_dir: Path, station_id: str, label: str) -> Path:
    return out_dir / "_done" / "stations" / station_id / f"{label}.done"


def _clean_done_path(out_dir: Path, station_id: str) -> Path:
    return out_dir / "_done" / "clean" / "prec_ip_zero_comma" / f"{station_id}.done"


def _mark_done(path: Path, chunk_start: date, chunk_end: date, rows: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{chunk_start.isoformat()},{chunk_end.isoformat()},rows={rows}\n", encoding="utf-8")


def _mark_done_if_settled(path: Path, chunk_start: date, chunk_end: date, rows: int) -> None:
    if chunk_end > utc_today() - timedelta(days=DAILY_SETTLE_DAYS):
        print(
            f"{path.stem}: bloque reciente o futuro, no lo marco como completo "
            f"(se volvera a descargar en la proxima ejecucion)",
            flush=True,
        )
        return
    _mark_done(path, chunk_start, chunk_end, rows)


def _mark_clean_done(path: Path, rows: int, replaced: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"rows={rows},prec_ip_to_zero_comma={replaced}\n", encoding="utf-8")


def _select_stations(stations: list[dict[str, Any]], station_ids: list[str] | None) -> list[dict[str, Any]]:
    if not station_ids:
        return stations
    wanted = set(station_ids)
    return [station for station in stations if station.get("indicativo") in wanted]


def _with_station_metadata(row: dict[str, Any], station: dict[str, Any]) -> dict[str, Any]:
    merged = dict(row)
    for key in ("indicativo", "nombre", "provincia", "altitud"):
        merged.setdefault(key, station.get(key, ""))
    return merged
