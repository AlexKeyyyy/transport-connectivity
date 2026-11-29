"""Data layer of the map (#36): the only place that knows where results come from.

The map reads published metrics (reference in docs/data-model.md, #32) and
reconstructs individual paths from the published graph. Sources: ``offline`` —
precomputed availability; ``sample`` — the fake stub ``sample_results.json``;
``db`` — published runs in PostgreSQL.

Two kinds of "nothing" are kept apart: ``ResultNotFound`` means the run or the rows were
never computed, while ``None`` as a value means the metric is undefined for that city,
for example no connection between two cities.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from itertools import pairwise
from os import getenv
from pathlib import Path
from typing import Any

from transport_connectivity.app import postgres
from transport_connectivity.resilience import Graph, adjacency, shortest_path

SOURCES = ("offline", "sample", "db")
OFFLINE_PATH = Path("data/normalized/map_accessibility.json")
SAMPLE_PATH = Path(__file__).with_name("sample_results.json")


class ResultNotFound(LookupError):
    """The requested run or rows do not exist in the source."""


@dataclass(frozen=True)
class City:
    city_id: str
    name: str
    region: str
    latitude: float | None
    longitude: float | None
    population: int | None


@dataclass(frozen=True)
class Reachable:
    city: City
    travel_time_sec: float


@dataclass(frozen=True)
class RouteLeg:
    origin: City
    destination: City
    transport_type: str
    seconds: Decimal


@dataclass(frozen=True)
class RouteGraph:
    cities: Mapping[str, City]
    times: Graph
    transport_types: Mapping[tuple[str, str], str]

    def find_route(self, origin: str, destination: str) -> list[RouteLeg] | None:
        path = shortest_path(self.times, origin, destination)
        if path is None:
            return None
        return [
            RouteLeg(self.cities[a], self.cities[b], self.transport_types[a, b], self.times[a][b])
            for a, b in pairwise(path)
        ]


def load_route_graph() -> RouteGraph | None:
    rows = postgres.route_graph_rows()
    if rows is None or not rows[0]:
        return None
    city_rows, edges = rows
    cities = {city.city_id: city for city in (City(*row) for row in city_rows)}
    times = adjacency(cities, ((a, b, seconds) for a, b, _, seconds in edges))
    transport_types = {(a, b): mode for a, b, mode, _ in edges}
    if len(transport_types) != len(edges):
        raise ValueError("Parallel edges are outside methodology 1.0")
    return RouteGraph(cities, times, transport_types)


@dataclass(frozen=True)
class _Sample:
    warning: str
    cities: tuple[City, ...]
    runs: tuple[dict[str, Any], ...]
    # (run index, metric) -> {(city_id, other_city_id | None): value}
    results: dict[tuple[int, str], dict[tuple[str, str | None], float | None]]


@lru_cache
def _load_sample(path: Path) -> _Sample:
    raw = json.loads(path.read_text(encoding="utf-8"))
    cities = tuple(City(**city) for city in raw["cities"])
    results: dict[tuple[int, str], dict[tuple[str, str | None], float | None]] = {}
    for block in raw["results"]:
        values = results.setdefault((block["run"], block["metric"]), {})
        for city, other, value in block["rows"]:
            other_id = None if other is None else cities[other].city_id
            values[(cities[city].city_id, other_id)] = value
    return _Sample(raw["warning"], cities, tuple(raw["runs"]), results)


def _sample(source: str) -> _Sample:
    if source == "sample":
        return _load_sample(SAMPLE_PATH)
    if source == "offline":
        return _load_sample(OFFLINE_PATH)
    raise ValueError(f"Неизвестный источник {source!r}; допустимо: {', '.join(SOURCES)}")


def _metric_values(
    data: _Sample, metric: str, parameters: Mapping[str, Any], scenario: Mapping[str, Any] | None
) -> dict[tuple[str, str | None], float | None]:
    for index, run in enumerate(data.runs):
        if run["parameters"] == dict(parameters) and run["scenario"] == scenario:
            values = data.results.get((index, metric))
            if values is not None:
                return values
    raise ResultNotFound(f"Нет расчёта {metric} с параметрами {dict(parameters)}")


def source_warning(source: str) -> str | None:
    """Text to show on the map when the source is not real data."""
    return _sample(source).warning if source != "db" else None


def load_cities(source: str = "sample") -> list[City]:
    cities = (
        (City(*row) for row in postgres.city_rows()) if source == "db" else _sample(source).cities
    )
    return sorted(cities, key=lambda city: (city.name, city.city_id))


def available_layers(source: str) -> tuple[str, ...]:
    combined = "multimodal" if source == "sample" else "best"
    layers = (combined, "road", "rail", "air")
    if source == "db":
        published = postgres.published_layers()
        return tuple(layer for layer in layers if layer in published)
    return layers


def find_cities(query: str, cities: list[City]) -> tuple[list[City], str | None]:
    """Search the published index when configured, otherwise match the local city list."""
    term = query.strip()
    if not term:
        return cities, None
    url = getenv("ELASTICSEARCH_URL")
    if url:
        try:
            from elasticsearch import ApiError, Elasticsearch, TransportError

            from transport_connectivity.search import search_cities
        except ModuleNotFoundError as error:
            if error.name not in ("elasticsearch", "transport_connectivity.search"):
                raise
            message = "Поиск Elasticsearch ещё не подключён. Используется список городов."
        else:
            try:
                with Elasticsearch(url, request_timeout=2, max_retries=0) as client:
                    hits = search_cities(client, term)
            except (ApiError, TransportError):
                message = "Поиск Elasticsearch недоступен. Используется список городов."
            else:
                by_id = {city.city_id: city for city in cities}
                return [by_id[hit["city_id"]] for hit in hits if hit["city_id"] in by_id], None
    else:
        message = None
    normalized = term.casefold().replace("ё", "е")
    return [
        city for city in cities if normalized in city.name.casefold().replace("ё", "е")
    ], message


def load_scenarios(source: str = "sample") -> list[dict[str, Any]]:
    """Distinct scenarios that have results, in run order."""
    if source == "db":
        return postgres.scenario_rows()
    scenarios: list[dict[str, Any]] = []
    for run in _sample(source).runs:
        if run["scenario"] is not None and run["scenario"] not in scenarios:
            scenarios.append(run["scenario"])
    return scenarios


def load_metric(
    metric: str,
    parameters: Mapping[str, Any],
    scenario: Mapping[str, Any] | None = None,
    source: str = "sample",
) -> dict[str, float | None]:
    """Read a published per-city metric for the requested parameters."""
    if source == "db":
        values = postgres.metric_values(metric, parameters, scenario)
        if not values:
            raise ResultNotFound(f"Нет расчёта {metric} с параметрами {dict(parameters)}")
    else:
        values = _metric_values(_sample(source), metric, parameters, scenario)
    return {city: value for (city, other), value in values.items() if other is None}


def load_travel_times(city_id: str, layer: str, source: str = "sample") -> dict[str, float | None]:
    """Travel time from the city to every other city; None — no connection."""
    parameters = {"layer": layer}
    if source == "db":
        values = postgres.metric_values("travel_time_sec", parameters, None, origin=city_id)
    else:
        values = _metric_values(_sample(source), "travel_time_sec", parameters, None)
    times = {
        other: value
        for (city, other), value in values.items()
        if city == city_id and other is not None
    }
    if not times:
        raise ResultNotFound(f"Нет расчёта времени в пути из города {city_id}")
    return times


def reachable_within(
    city_id: str, layer: str, threshold_sec: int, source: str = "sample"
) -> list[Reachable]:
    """Cities reachable within the threshold, nearest first."""
    cities = {city.city_id: city for city in load_cities(source)}
    times = load_travel_times(city_id, layer, source)
    reached = [
        Reachable(cities[other], seconds)
        for other, seconds in times.items()
        if seconds is not None and seconds <= threshold_sec
    ]
    return sorted(reached, key=lambda item: (item.travel_time_sec, item.city.name))
