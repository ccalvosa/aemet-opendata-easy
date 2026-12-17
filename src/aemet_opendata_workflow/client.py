from __future__ import annotations

import http.client
import io
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from datetime import date
from typing import Any


BASE_URL = "https://opendata.aemet.es/opendata/api"


class AemetError(RuntimeError):
    """Raised when AEMET OpenData cannot complete a request."""


@dataclass(frozen=True)
class AemetClient:
    api_key: str
    base_url: str = BASE_URL
    timeout: int = 60
    retries: int = 8
    sleep: float = 1.0

    def stations(self) -> list[dict[str, Any]]:
        return self._get_payload(
            "/valores/climatologicos/inventarioestaciones/todasestaciones"
        )

    def daily_values(self, station_id: str, start: date, end: date) -> list[dict[str, Any]]:
        return self.daily_values_for_stations([station_id], start, end)

    def daily_values_for_stations(
        self, station_ids: list[str], start: date, end: date
    ) -> list[dict[str, Any]]:
        start_s = _aemet_datetime(start)
        end_s = _aemet_datetime(end)
        station_s = urllib.parse.quote(",".join(station_ids), safe=",")
        endpoint = (
            "/valores/climatologicos/diarios/datos/"
            f"fechaini/{start_s}/fechafin/{end_s}/estacion/{station_s}"
        )
        return self._get_payload(endpoint)

    def daily_values_all_stations(self, start: date, end: date) -> list[dict[str, Any]]:
        start_s = _aemet_datetime(start)
        end_s = _aemet_datetime(end)
        endpoint = (
            "/valores/climatologicos/diarios/datos/"
            f"fechaini/{start_s}/fechafin/{end_s}/todasestaciones"
        )
        return self._get_payload(endpoint)

    def conventional_observations(self, station_id: str) -> list[dict[str, Any]]:
        station_s = urllib.parse.quote(station_id, safe="")
        endpoint = f"/observacion/convencional/datos/estacion/{station_s}"
        return self._get_payload(endpoint)

    def conventional_observations_all_stations(self) -> list[dict[str, Any]]:
        return self._get_payload("/observacion/convencional/todas")

    def hourly_history_csv(self, station_id: str) -> str | None:
        """Full hourly history of one station as CSV text (``;`` separated).

        AEMET serves this product as a ZIP holding ``{idema}.csv`` encoded in
        ISO-8859-15. Returns None when AEMET has no hourly data for the station.
        """
        station_s = urllib.parse.quote(station_id, safe="")
        endpoint = f"/valores/climatologicos/horarios/datos/historicos/estacion/{station_s}"
        data_url = self._get_data_url(endpoint)
        if data_url is None:
            return None
        body = self._get_bytes(data_url)
        return _csv_text_from_zip(body, station_id)

    def _get_data_url(self, endpoint: str) -> str | None:
        response = self._get_json(self._api_url(endpoint))
        data_url = response.get("datos")
        if data_url:
            return data_url
        status = response.get("estado")
        description = response.get("descripcion") or ""
        if status == 404 and "rango de fechas" in description.lower():
            raise AemetError(description)
        if status == 404:
            return None
        raise AemetError(f"AEMET did not return a data URL: {description or response}")

    def _get_payload(self, endpoint: str) -> list[dict[str, Any]]:
        data_url = self._get_data_url(endpoint)
        if data_url is None:
            return []

        data = self._get_json(data_url)
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            return [data]
        raise AemetError(f"Unexpected AEMET payload type: {type(data).__name__}")

    def _api_url(self, endpoint: str) -> str:
        url = f"{self.base_url.rstrip('/')}/{endpoint.lstrip('/')}"
        query = urllib.parse.urlencode({"api_key": self.api_key})
        return f"{url}/?{query}"

    def _get_json(self, url: str) -> Any:
        return self._request(url, parse_json=True)

    def _get_bytes(self, url: str) -> bytes:
        return self._request(url, parse_json=False)

    def _request(self, url: str, *, parse_json: bool) -> Any:
        last_error: Exception | None = None
        retry_statuses = {429, 500, 502, 503, 504}

        for attempt in range(1, self.retries + 1):
            try:
                request = urllib.request.Request(
                    url,
                    headers={
                        "Accept": "application/json" if parse_json else "*/*",
                        "User-Agent": "aemet-opendata-workflow/0.1.0",
                    },
                )
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    charset = response.headers.get_content_charset() or "utf-8"
                    raw = response.read()
                if self.sleep:
                    time.sleep(self.sleep)
                if not parse_json:
                    return raw
                return json.loads(raw.decode(charset, errors="replace"))
            except urllib.error.HTTPError as exc:
                if exc.code == 404 and parse_json:
                    return _json_from_http_error(exc)
                last_error = exc
                if exc.code not in retry_statuses:
                    break
                delay = _retry_delay(attempt, exc)
            except (
                urllib.error.URLError,
                TimeoutError,
                http.client.RemoteDisconnected,
                http.client.IncompleteRead,
                ConnectionError,
                json.JSONDecodeError,
            ) as exc:
                last_error = exc
                delay = min(2**attempt, 30)

            if attempt < self.retries:
                time.sleep(delay)

        safe_url = _sanitize_url(url)
        raise AemetError(f"Cannot fetch {safe_url}: {last_error}") from last_error


def _json_from_http_error(exc: urllib.error.HTTPError) -> dict[str, Any]:
    try:
        charset = exc.headers.get_content_charset() or "utf-8"
        body = exc.read().decode(charset, errors="replace")
        data = json.loads(body)
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"estado": exc.code, "descripcion": exc.reason or "HTTP error"}


def _csv_text_from_zip(body: bytes, station_id: str) -> str | None:
    if not body.startswith(b"PK"):
        # AEMET sometimes answers the data URL with a JSON error instead of a ZIP.
        try:
            info = json.loads(body.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            raise AemetError(f"{station_id}: unexpected hourly payload (not a ZIP)") from None
        if isinstance(info, dict) and info.get("estado") == 404:
            return None
        raise AemetError(f"{station_id}: unexpected hourly payload: {info}")

    try:
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            members = [name for name in archive.namelist() if name.lower().endswith(".csv")]
            if not members:
                raise AemetError(f"{station_id}: hourly ZIP has no CSV ({archive.namelist()})")
            raw = archive.read(members[0])
    except zipfile.BadZipFile as exc:
        raise AemetError(f"{station_id}: corrupt hourly ZIP: {exc}") from exc

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("iso-8859-15")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _aemet_datetime(day: date) -> str:
    return f"{day.isoformat()}T00:00:00UTC"


def _retry_delay(attempt: int, exc: urllib.error.HTTPError) -> float:
    retry_after = exc.headers.get("Retry-After") if exc.headers else None
    if retry_after:
        try:
            return min(float(retry_after), 300.0)
        except ValueError:
            pass
    if exc.code == 429:
        return min(10.0 * (2 ** (attempt - 1)), 300.0)
    return min(2.0 * (2 ** (attempt - 1)), 60.0)


def _sanitize_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    query = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    safe_query = urllib.parse.urlencode([
        (key, "***" if key.lower() == "api_key" else value) for key, value in query
    ])
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, safe_query, parsed.fragment))
