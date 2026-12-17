from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Iterable


DAILY_COLUMNS = [
    "fecha",
    "indicativo",
    "nombre",
    "provincia",
    "altitud",
    "tmed",
    "prec",
    "tmin",
    "horatmin",
    "tmax",
    "horatmax",
    "dir",
    "velmedia",
    "racha",
    "horaracha",
    "sol",
    "presMax",
    "horaPresMax",
    "presMin",
    "horaPresMin",
]

TMAX_TMIN_COLUMNS = [
    "fecha",
    "indicativo",
    "nombre",
    "provincia",
    "tmax",
    "tmin",
    "horatmax",
    "horatmin",
]


def write_json(path: Path, rows: Any, overwrite: bool = True) -> None:
    if path.exists() and not overwrite:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]], overwrite: bool = True) -> int:
    if path.exists() and not overwrite:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True))
            handle.write("\n")
            count += 1
    return count


def write_csv(
    path: Path,
    rows: Iterable[dict[str, Any]],
    columns: list[str] | None = None,
    overwrite: bool = True,
) -> int:
    if path.exists() and not overwrite:
        return 0

    rows_list = list(rows)
    if columns is None:
        columns = _columns_from_rows(rows_list)

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows_list)
    return len(rows_list)


def _columns_from_rows(rows: list[dict[str, Any]]) -> list[str]:
    columns: list[str] = []
    for preferred in DAILY_COLUMNS:
        if any(preferred in row for row in rows):
            columns.append(preferred)
    for row in rows:
        for key in row:
            if key not in columns:
                columns.append(key)
    return columns
