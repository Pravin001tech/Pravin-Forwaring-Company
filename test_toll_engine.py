"""Unit and local HTTP integration tests for the India Toll Route Calculator."""

from __future__ import annotations

import json
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from api.index import handler as VercelHandler
from app import TollAppHandler
from toll_engine import (
    TollDataset,
    compute_fuel_cost,
    parse_coordinate_pair,
)

DATA_PATH = Path(__file__).resolve().parent / "data" / "all_india_toll_plazas.json"


class TollEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.dataset = TollDataset(DATA_PATH)

    def test_coordinate_parsing(self) -> None:
        self.assertEqual(parse_coordinate_pair("17.685435", "83.149931"), (17.685435, 83.149931))
        self.assertEqual(parse_coordinate_pair("22.625 (approx.)", "72.365 (approx.)"), (22.625, 72.365))
        self.assertEqual(parse_coordinate_pair("78.181175 E", "29.856345 N"), (29.856345, 78.181175))
        self.assertIsNone(parse_coordinate_pair("17.702725", "17.702725"))
        self.assertIsNone(parse_coordinate_pair(None, "77.5"))

    def test_dataset_loads_and_unescapes(self) -> None:
        stats = self.dataset.stats()
        self.assertEqual(stats["total_records"], 1713)
        self.assertGreaterEqual(stats["indexed_plazas"], 1705)
        for p in self.dataset.plazas:
            self.assertNotIn("&amp;", p.raw.get("tollplaza_name") or "")

    def test_route_matching_and_fuel(self) -> None:
        # Locate Khalapur & Talegaon in the dataset and build a polyline passing straight through them
        khalapur = next(p for p in self.dataset.plazas if "khalapur" in (p.raw.get("tollplaza_name") or "").lower())
        talegaon = next(p for p in self.dataset.plazas if "talegaon" in (p.raw.get("tollplaza_name") or "").lower())
        poly = [
            [72.8777, 19.0760],
            [khalapur.lon, khalapur.lat],
            [talegaon.lon, talegaon.lat],
            [73.8567, 18.5204],
        ]
        res_car = self.dataset.match_route(poly, vehicle_class="car", trip_type="single", buffer_m=150)
        names = [p["name"] for p in res_car["plazas"]]
        self.assertIn(khalapur.raw["tollplaza_name"], names)
        self.assertIn(talegaon.raw["tollplaza_name"], names)
        # Ensure driving order (Khalapur before Talegaon from Mumbai -> Pune)
        self.assertLess(names.index(khalapur.raw["tollplaza_name"]), names.index(talegaon.raw["tollplaza_name"]))
        self.assertGreaterEqual(res_car["summary"]["total_toll_inr"], 320.0)

        fuel = compute_fuel_cost(150.0, fuel_type="petrol", mileage=15.0, fuel_price=105.0)
        self.assertEqual(fuel["units_consumed"], 10.0)
        self.assertEqual(fuel["fuel_cost_inr"], 1050.0)

        # Closed-loop expressway plaza with None rate should be tagged closed_loop_zero, not missing
        shedung_cl = next(p for p in self.dataset.plazas if "shedung" in (p.raw.get("tollplaza_name") or "").lower() and "close loop" in (p.raw.get("tollplaza_name") or "").lower())
        cl_poly = [[shedung_cl.lon - 0.01, shedung_cl.lat], [shedung_cl.lon + 0.01, shedung_cl.lat]]
        res_cl = self.dataset.match_route(cl_poly, vehicle_class="car", trip_type="single", buffer_m=150)
        matched_cl = next(p for p in res_cl["plazas"] if p["tollplaza_id"] == shedung_cl.raw["tollplaza_id"])
        self.assertEqual(matched_cl["rate_status"], "closed_loop_zero")
        self.assertGreaterEqual(res_cl["summary"]["closed_loop_zero_count"], 1)

    def test_local_http_endpoints(self) -> None:
        class TestHandler(TollAppHandler):
            pass

        TestHandler.dataset = self.dataset
        server = ThreadingHTTPServer(("127.0.0.1", 0), TestHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(f"http://127.0.0.1:{port}/", timeout=5) as r:
                self.assertEqual(r.status, 200)
                self.assertIn(b"India Toll", r.read())

            with opener.open(f"http://127.0.0.1:{port}/api/health", timeout=5) as r:
                health = json.loads(r.read().decode("utf-8"))
                self.assertTrue(health["ok"])
                self.assertEqual(health["dataset"]["total_records"], 1713)

            with opener.open(f"http://127.0.0.1:{port}/static/app.js", timeout=5) as r:
                self.assertEqual(r.status, 200)
                self.assertIn(b"calculateRoute", r.read())

            with opener.open(f"http://127.0.0.1:{port}/api/plazas?q=Khalapur", timeout=5) as r:
                plazas = json.loads(r.read().decode("utf-8"))
                self.assertGreaterEqual(plazas["count"], 1)
        finally:
            server.shutdown()
            server.server_close()

    def test_vercel_handler_entrypoint(self) -> None:
        server = ThreadingHTTPServer(("127.0.0.1", 0), VercelHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(f"http://127.0.0.1:{port}/api/health", timeout=5) as r:
                health = json.loads(r.read().decode("utf-8"))
                self.assertTrue(health["ok"])
                self.assertEqual(health["dataset"]["total_records"], 1713)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
