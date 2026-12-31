#!/usr/bin/env python3
"""Local web server for the India Toll & Route Cost Calculator."""

from __future__ import annotations

import argparse
import json
import mimetypes
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from toll_engine import TollDataset, compute_fuel_cost

ROOT_DIR = Path(__file__).resolve().parent
DATA_PATH = ROOT_DIR / "data" / "all_india_toll_plazas.json"
STATIC_DIR = ROOT_DIR / "public"

USER_AGENT = "IndiaTollRouteCalculator/1.0 (local-app)"
_CACHE_LOCK = threading.Lock()
_GEOCODE_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_CACHE_TTL_S = 600.0


def _http_get_json(url: str, timeout: int = 12) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def geocode_india(query: str, limit: int = 6) -> list[dict[str, Any]]:
    """Search Indian locations using Photon with automatic Nominatim fallback."""
    q = query.strip()
    if len(q) < 2:
        return []

    cache_key = f"{q.lower()}::{limit}"
    now = time.time()
    with _CACHE_LOCK:
        cached = _GEOCODE_CACHE.get(cache_key)
        if cached and (now - cached[0]) < _CACHE_TTL_S:
            return cached[1]

    results: list[dict[str, Any]] = []

    # 1. Photon by Komoot (fast, OSM-backed, India bbox biased)
    try:
        params = urllib.parse.urlencode(
            {
                "q": q,
                "limit": limit,
                "lang": "en",
                "lat": 22.5,
                "lon": 79.0,
                "bbox": "68.0,6.0,98.0,38.0",
            }
        )
        data = _http_get_json(f"https://photon.komoot.io/api/?{params}", timeout=8)
        for feat in data.get("features") or []:
            coords = (feat.get("geometry") or {}).get("coordinates") or []
            props = feat.get("properties") or {}
            if len(coords) != 2:
                continue
            lon, lat = float(coords[0]), float(coords[1])
            if not (6.0 <= lat <= 38.0 and 68.0 <= lon <= 98.0):
                continue
            parts = [
                props.get("name"),
                props.get("city") or props.get("town") or props.get("county"),
                props.get("state"),
                props.get("country"),
            ]
            label = ", ".join(dict.fromkeys(str(p).strip() for p in parts if p))
            results.append(
                {
                    "label": label or q,
                    "lat": round(lat, 6),
                    "lon": round(lon, 6),
                    "type": props.get("osm_value") or props.get("type") or "place",
                    "provider": "photon",
                }
            )
    except Exception:  # noqa: BLE001
        results = []

    # 2. Fallback to Nominatim if Photon returned nothing or failed
    if not results:
        try:
            params = urllib.parse.urlencode(
                {
                    "q": q,
                    "countrycodes": "in",
                    "format": "jsonv2",
                    "limit": limit,
                    "addressdetails": 1,
                }
            )
            data = _http_get_json(
                f"https://nominatim.openstreetmap.org/search?{params}", timeout=10
            )
            for item in data or []:
                lat = float(item["lat"])
                lon = float(item["lon"])
                results.append(
                    {
                        "label": item.get("display_name") or q,
                        "lat": round(lat, 6),
                        "lon": round(lon, 6),
                        "type": item.get("type") or "place",
                        "provider": "nominatim",
                    }
                )
        except Exception:  # noqa: BLE001
            results = []

    with _CACHE_LOCK:
        _GEOCODE_CACHE[cache_key] = (now, results)
    return results


def fetch_osrm_routes(
    origin_lat: float,
    origin_lon: float,
    dest_lat: float,
    dest_lon: float,
) -> list[dict[str, Any]]:
    """Fetch driving routes (including alternatives) from OSRM public server."""
    coords = f"{origin_lon:.6f},{origin_lat:.6f};{dest_lon:.6f},{dest_lat:.6f}"
    url = (
        f"https://router.project-osrm.org/route/v1/driving/{coords}"
        "?overview=full&geometries=geojson&alternatives=3&steps=false"
    )
    data = _http_get_json(url, timeout=15)
    if data.get("code") != "Ok" or not data.get("routes"):
        raise RuntimeError(f"OSRM routing failed: {data.get('message') or data.get('code')}")
    return data["routes"]


def _resolve_endpoint(val: Any, role: str) -> dict[str, Any]:
    if isinstance(val, dict) and val.get("lat") is not None and val.get("lon") is not None:
        return {
            "label": str(val.get("label") or f"{val['lat']}, {val['lon']}"),
            "lat": float(val["lat"]),
            "lon": float(val["lon"]),
        }
    if isinstance(val, str) and val.strip():
        matches = geocode_india(val.strip(), limit=1)
        if not matches:
            raise ValueError(f"Could not geocode {role}: '{val}'")
        return matches[0]
    raise ValueError(f"Invalid {role}; provide a place name or lat/lon coordinates.")


def format_duration(seconds: float) -> str:
    mins = int(round(seconds / 60.0))
    hrs, rem = divmod(mins, 60)
    return f"{hrs}h {rem}m" if hrs else f"{rem}m"


class TollAppHandler(BaseHTTPRequestHandler):
    dataset: TollDataset

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
        # Keep console logs concise and avoid reverse DNS lookups on serverless
        print(f"[HTTP] {format % args}", flush=True)

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, file_path: Path) -> None:
        if not file_path.is_file():
            self.send_error(404, "Not found")
            return
        mime, _ = mimetypes.guess_type(str(file_path))
        content = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", f"{mime or 'application/octet-stream'}; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/":
            self._send_file(STATIC_DIR / "index.html")
            return

        if path.startswith("/static/"):
            rel = path[len("/static/") :]
            static_assets = (STATIC_DIR / "static").resolve()
            target = (static_assets / rel).resolve()
            if not str(target).startswith(str(static_assets)):
                self.send_error(403, "Forbidden")
                return
            self._send_file(target)
            return

        if path == "/api/health":
            self._send_json(200, {"ok": True, "dataset": self.dataset.stats()})
            return

        if path == "/api/geocode":
            q = (qs.get("q") or [""])[0]
            limit = min(10, max(1, int((qs.get("limit") or ["6"])[0])))
            try:
                matches = geocode_india(q, limit=limit)
                self._send_json(200, {"results": matches})
            except Exception as exc:  # noqa: BLE001
                self._send_json(502, {"error": str(exc)})
            return

        if path == "/api/plazas":
            q = (qs.get("q") or [""])[0]
            state = (qs.get("state") or [""])[0]
            limit = min(2000, max(1, int((qs.get("limit") or ["500"])[0])))
            plazas = self.dataset.search_plazas(query=q, state=state, limit=limit)
            self._send_json(200, {"count": len(plazas), "plazas": plazas})
            return

        self.send_error(404, "Endpoint not found")

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/api/route-cost":
            self.send_error(404, "Endpoint not found")
            return

        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            self._send_json(400, {"error": f"Invalid JSON request: {exc}"})
            return

        try:
            origin = _resolve_endpoint(body.get("origin"), "origin")
            destination = _resolve_endpoint(body.get("destination"), "destination")
            vehicle_class = str(body.get("vehicle_class") or "car")
            trip_type = str(body.get("trip_type") or "single")
            fuel_type = str(body.get("fuel_type") or "petrol")
            mileage = float(body["mileage"]) if body.get("mileage") else None
            fuel_price = float(body["fuel_price"]) if body.get("fuel_price") is not None else None
            buffer_m = max(30.0, min(1000.0, float(body.get("buffer_m") or 150.0)))

            osrm_routes = fetch_osrm_routes(
                origin["lat"], origin["lon"], destination["lat"], destination["lon"]
            )
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        except Exception as exc:  # noqa: BLE001
            self._send_json(502, {"error": str(exc)})
            return

        dist_mult = 2.0 if trip_type == "return" else 1.0
        evaluated_routes: list[dict[str, Any]] = []

        for idx, route in enumerate(osrm_routes):
            coords = (route.get("geometry") or {}).get("coordinates") or []
            one_way_km = round(float(route.get("distance") or 0.0) / 1000.0, 2)
            duration_s = float(route.get("duration") or 0.0)
            matched = self.dataset.match_route(
                coords,
                vehicle_class=vehicle_class,
                trip_type=trip_type,
                buffer_m=buffer_m,
            )
            fuel = compute_fuel_cost(
                distance_km=one_way_km * dist_mult,
                fuel_type=fuel_type,
                mileage=mileage,
                fuel_price=fuel_price,
            )
            toll_total = matched["summary"]["total_toll_inr"]
            total_cost = round(toll_total + fuel["fuel_cost_inr"], 2)

            evaluated_routes.append(
                {
                    "route_index": idx,
                    "name": f"Route {idx + 1}",
                    "distance_km": one_way_km,
                    "trip_distance_km": round(one_way_km * dist_mult, 2),
                    "duration_s": round(duration_s),
                    "duration_text": format_duration(duration_s),
                    "geometry": route.get("geometry"),
                    "toll_plazas": matched["plazas"],
                    "toll_summary": matched["summary"],
                    "fuel_summary": fuel,
                    "total_cost_inr": total_cost,
                    "badges": [],
                }
            )

        if evaluated_routes:
            fastest_idx = min(range(len(evaluated_routes)), key=lambda i: evaluated_routes[i]["duration_s"])
            evaluated_routes[fastest_idx]["badges"].append("Fastest")

            complete_indices = [
                i
                for i, rt in enumerate(evaluated_routes)
                if rt["toll_summary"]["missing_rate_count"] == 0
                and rt["toll_summary"]["closed_loop_zero_count"] == 0
            ]
            cheapest_pool = complete_indices if complete_indices else list(range(len(evaluated_routes)))
            cheapest_idx = min(cheapest_pool, key=lambda i: evaluated_routes[i]["total_cost_inr"])
            evaluated_routes[cheapest_idx]["badges"].append("Cheapest")

            for rt in evaluated_routes:
                if (
                    rt["toll_summary"]["missing_rate_count"] > 0
                    or rt["toll_summary"]["closed_loop_zero_count"] > 0
                ):
                    rt["badges"].append("Partial / Closed-Loop")

        self._send_json(
            200,
            {
                "origin": origin,
                "destination": destination,
                "buffer_m": buffer_m,
                "routes": evaluated_routes,
            },
        )


def run_server(host: str = "127.0.0.1", port: int = 8000) -> None:
    dataset = TollDataset(DATA_PATH)
    stats = dataset.stats()
    print(
        f"[TollApp] Loaded {stats['indexed_plazas']}/{stats['total_records']} toll plazas "
        f"(NHAI={stats['nhai_live']}, State/NETC={stats['state_netc']}, skipped={stats['skipped_invalid_coords']})",
        flush=True,
    )

    class BoundHandler(TollAppHandler):
        pass

    BoundHandler.dataset = dataset
    server = ThreadingHTTPServer((host, port), BoundHandler)
    print(f"[TollApp] Listening on http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[TollApp] Shutting down.", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="India Toll & Route Cost Calculator Server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    run_server(host=args.host, port=args.port)
