"""Audit a local OSRM Table against the published road matrix for the same cities."""

import argparse
import csv
import hashlib
import json
import math
import statistics
import time
from itertools import product
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

BLOCK_SIZE = 50
THRESHOLD_SECONDS = 21600


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def blocks(values):
    return [values[start : start + BLOCK_SIZE] for start in range(0, len(values), BLOCK_SIZE)]


def fetch(url, version):
    with urlopen(url, timeout=180) as response:
        payload = json.load(response)
    if payload["code"] != "Ok" or payload.get("data_version") != version:
        raise ValueError(f"Unexpected OSRM code or snapshot: {url}")
    return payload


def coordinate(city):
    return f"{city['longitude']},{city['latitude']}"


def write_json(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def table(endpoint, version, sources, destinations):
    waypoints = {city["city_id"]: city for city in [*sources, *destinations]}
    indexes = {ident: i for i, ident in enumerate(waypoints)}
    coordinates = ";".join(coordinate(city) for city in waypoints.values())
    query = urlencode(
        {
            "annotations": "duration,distance",
            "sources": ";".join(str(indexes[city["city_id"]]) for city in sources),
            "destinations": ";".join(str(indexes[city["city_id"]]) for city in destinations),
            "generate_hints": "false",
        }
    )
    url = f"{endpoint}/table/v1/driving/{coordinates}?{query}"
    result = fetch(url, version)
    for field in ("distances", "durations"):
        if len(result[field]) != len(sources) or any(
            len(row) != len(destinations) for row in result[field]
        ):
            raise ValueError(f"Invalid {field} shape: {url}")
    if len(result["sources"]) != len(sources) or len(result["destinations"]) != len(destinations):
        raise ValueError(f"OSRM returned unexpected waypoint count: {url}")
    return url, result


def finite_nonnegative(value):
    return isinstance(value, (int, float)) and math.isfinite(value) and value >= 0


def compare(endpoint, version, cities, baseline, max_snap, output):
    results = []
    requests = []
    city_blocks = blocks(cities)
    for number, (sources, destinations) in enumerate(product(city_blocks, repeat=2), 1):
        start = time.perf_counter()
        url, data = table(endpoint, version, sources, destinations)
        requests.append(
            {
                "number": number,
                "rows": len(sources),
                "columns": len(destinations),
                "seconds": round(time.perf_counter() - start, 3),
            }
        )
        write_json(output / f"table-{number:02}.json", {"url": url, "response": data})
        for row, origin in enumerate(sources):
            for column, target in enumerate(destinations):
                key = origin["city_id"], target["city_id"]
                if key[0] == key[1]:
                    continue
                duration = data["durations"][row][column]
                distance = data["distances"][row][column]
                source_snap = data["sources"][row]["distance"]
                target_snap = data["destinations"][column]["distance"]
                if not finite_nonnegative(source_snap) or not finite_nonnegative(target_snap):
                    raise ValueError(f"Invalid OSRM snap distance for {key}")
                if (duration is None) != (distance is None) or (
                    duration is not None
                    and not (finite_nonnegative(duration) and finite_nonnegative(distance))
                ):
                    raise ValueError(f"Invalid duration or distance for {key}")
                status = "ok"
                if max(source_snap, target_snap) > max_snap:
                    status = "snap_too_far"
                elif duration is None:
                    status = "unreachable"
                results.append(
                    {
                        "from_city_id": key[0],
                        "to_city_id": key[1],
                        "from": origin["name"],
                        "to": target["name"],
                        "baseline_sec": baseline[key],
                        "osrm_sec": duration,
                        "osrm_distance_m": distance,
                        "from_snap_m": round(source_snap, 2),
                        "to_snap_m": round(target_snap, 2),
                        "status": status,
                    }
                )
        print(f"Table {number}/{len(city_blocks) ** 2}: {requests[-1]['seconds']:.3f}s", flush=True)
    return results, requests


def summarize(results, cities):
    matched = [row for row in results if row["baseline_sec"] is not None and row["status"] == "ok"]
    counts = {key: 0 for key in ("ok", "unreachable", "snap_too_far")}
    per_city = {
        row["city_id"]: {"city": row["name"], "compared": 0, "baseline_6h": 0, "osrm_6h": 0}
        for row in cities
    }
    for row in results:
        counts[row["status"]] += 1
    entered = []
    left = []
    for row in matched:
        eligible_before = row["baseline_sec"] <= THRESHOLD_SECONDS
        eligible_after = row["osrm_sec"] <= THRESHOLD_SECONDS
        tally = per_city[row["from_city_id"]]
        tally["compared"] += 1
        tally["baseline_6h"] += eligible_before
        tally["osrm_6h"] += eligible_after
        if eligible_after and not eligible_before:
            entered.append(row)
        elif eligible_before and not eligible_after:
            left.append(row)
    summary = {
        "expected_pairs": len(results),
        "status_counts": counts,
        "baseline_has_time": sum(row["baseline_sec"] is not None for row in results),
        "osrm_has_time_unfiltered": sum(row["osrm_sec"] is not None for row in results),
        "common_pairs": len(matched),
        "baseline_6h_common": sum(city["baseline_6h"] for city in per_city.values()),
        "osrm_6h_common": sum(city["osrm_6h"] for city in per_city.values()),
        "newly_within_6h": len(entered),
        "no_longer_within_6h": len(left),
        "median_abs_delta_min": round(
            statistics.median(abs(row["osrm_sec"] - row["baseline_sec"]) for row in matched) / 60,
            2,
        ),
        "median_delta_min": round(
            statistics.median(row["osrm_sec"] - row["baseline_sec"] for row in matched) / 60,
            2,
        ),
        "per_city": list(per_city.values()),
    }
    return summary, entered, left


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", default="http://127.0.0.1:55372")
    parser.add_argument("--version", default="2026-11-19T00:59:40Z")
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-snap-m", type=float, default=1000)
    args = parser.parse_args()
    file_cities = args.snapshot / "cities.csv"
    file_measurements = args.snapshot / "route_measurements.csv"
    cities = read_csv(file_cities)
    city_ids = {row["city_id"]: row for row in cities}
    if len(city_ids) != len(cities) or len(cities) < 2:
        raise ValueError("City identifiers must be unique")
    baseline = {}
    for row in read_csv(file_measurements):
        if row["transport_type"] != "road":
            continue
        key = row["from_city_id"], row["to_city_id"]
        duration = float(row["duration_sec"]) if row["duration_sec"] else None
        if (
            key[0] not in city_ids
            or key[1] not in city_ids
            or key[0] == key[1]
            or key in baseline
            or (duration is not None and not finite_nonnegative(duration))
        ):
            raise ValueError(f"Unexpected baseline road measurement {key}")
        baseline[key] = duration
    if len(baseline) != len(cities) * (len(cities) - 1):
        raise ValueError("Baseline must contain one entry for each ordered pair")
    if not finite_nonnegative(args.max_snap_m):
        raise ValueError("Invalid snap threshold")
    endpoint = args.endpoint.rstrip("/")
    args.output.mkdir(parents=True, exist_ok=False)
    results, requests = compare(
        endpoint, args.version, cities, baseline, args.max_snap_m, args.output
    )
    if len(results) != len(baseline):
        raise ValueError("OSRM requests did not cover all ordered pairs")
    summary, entered, left = summarize(results, cities)
    names = {row["name"]: row for row in cities if row["name"] in ("Москва", "Орёл")}
    if len(names) == 2:
        pair = names["Москва"], names["Орёл"]
        example = next(
            row
            for row in results
            if (row["from_city_id"], row["to_city_id"]) == tuple(city["city_id"] for city in pair)
        )
        route_url = (
            endpoint
            + "/route/v1/driving/"
            + ";".join(coordinate(city) for city in pair)
            + "?overview=simplified&geometries=geojson&steps=false&generate_hints=false"
        )
        write_json(
            args.output / "route-example.json",
            {"url": route_url, "response": fetch(route_url, args.version)},
        )
        url, response = table(endpoint, args.version, pair, pair)
        write_json(args.output / "table-example.json", {"url": url, "response": response})
        summary["example"] = example
    if entered:
        summary["entered_example"] = min(
            entered, key=lambda row: row["baseline_sec"] - row["osrm_sec"]
        )
    if left:
        summary["left_example"] = min(left, key=lambda row: row["osrm_sec"] - row["baseline_sec"])
    with (args.output / "pairs.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(results[0]))
        writer.writeheader()
        writer.writerows(results)
    summary.update(
        {
            "status": "complete",
            "city_count": len(cities),
            "data_version": args.version,
            "threshold_sec": THRESHOLD_SECONDS,
            "max_snap_m": args.max_snap_m,
            "requests": requests,
            "input_sha256": {
                file.name: hashlib.sha256(file.read_bytes()).hexdigest()
                for file in (file_cities, file_measurements)
            },
        }
    )
    write_json(args.output / "report.json", summary)


if __name__ == "__main__":
    main()
