"""Published OSRM audit used by the interactive map."""

import csv
import json
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

from transport_connectivity.app.data import City


def load_audit(
    snapshot: Path, audit: Path
) -> tuple[str, list[City], dict[tuple[str, str], tuple[float | None, float | None]]]:
    report = json.loads((audit / "report.json").read_text(encoding="utf-8"))
    if report["status"] != "complete":
        raise ValueError("Отчёт OSRM не завершён.")
    cities_path = snapshot / "cities.csv"
    if sha256(cities_path.read_bytes()).hexdigest() != report["input_sha256"]["cities.csv"]:
        raise ValueError("Справочник городов отличается от использованного в расчёте OSRM.")
    with cities_path.open(encoding="utf-8-sig", newline="") as stream:
        cities = [
            City(
                row["city_id"],
                row["name"],
                row["region"],
                float(row["latitude"]),
                float(row["longitude"]),
                int(row["population"]) if row["population"] else None,
            )
            for row in csv.DictReader(stream)
        ]
    pairs = {}
    with (audit / "pairs.csv").open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            key = row["from_city_id"], row["to_city_id"]
            if key in pairs:
                raise ValueError("Матрица OSRM содержит повтор направления.")
            pairs[key] = (
                float(row["baseline_sec"]) if row["baseline_sec"] else None,
                float(row["osrm_sec"]) if row["status"] == "ok" else None,
            )
    ids = {city.city_id for city in cities}
    if len(cities) != report["city_count"] or set(pairs) != {
        (origin, destination) for origin in ids for destination in ids if origin != destination
    }:
        raise ValueError("Справочник городов не соответствует матрице OSRM.")
    return report["data_version"], sorted(cities, key=lambda city: city.name), pairs


def route(endpoint: str, origin: City, destination: City, version: str) -> dict:
    coordinates = (
        f"{origin.longitude},{origin.latitude};{destination.longitude},{destination.latitude}"
    )
    query = urlencode({"overview": "full", "geometries": "geojson", "steps": "false"})
    with urlopen(
        f"{endpoint.rstrip('/')}/route/v1/driving/{coordinates}?{query}", timeout=15
    ) as result:
        response = json.load(result)
    if response["code"] != "Ok" or response.get("data_version") != version:
        raise ValueError("Ответ Route относится к другому снимку или маршрут отсутствует.")
    return response["routes"][0]
