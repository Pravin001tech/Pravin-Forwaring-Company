"""Spatial route-matching and Indian toll/fuel cost calculation engine."""

from __future__ import annotations

import html
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

EARTH_RADIUS_M = 6_371_000.0

# Representative Indian benchmark fuel prices (INR per L / kg / kWh) used as editable defaults.
DEFAULT_FUEL_PRICES: dict[str, dict[str, Any]] = {
    "petrol": {"label": "Petrol", "unit": "₹/L", "default_price": 103.5, "default_mileage": 16.0, "mileage_unit": "km/L"},
    "diesel": {"label": "Diesel", "unit": "₹/L", "default_price": 90.0, "default_mileage": 20.0, "mileage_unit": "km/L"},
    "cng": {"label": "CNG", "unit": "₹/kg", "default_price": 80.0, "default_mileage": 24.0, "mileage_unit": "km/kg"},
    "ev": {"label": "Electric (EV)", "unit": "₹/kWh", "default_price": 10.0, "default_mileage": 7.0, "mileage_unit": "km/kWh"},
}

VEHICLE_CLASSES: dict[str, dict[str, Any]] = {
    "two_wheeler": {
        "label": "2-Wheeler",
        "fields": {
            "single": "two_wheeler_single",
            "return": "two_wheeler_single",
            "monthly": "two_wheeler_single",
            "commercial": "two_wheeler_single",
        },
    },
    "car": {
        "label": "Car / Jeep / Van",
        "fields": {
            "single": "car_single",
            "return": "car_return",
            "monthly": "car_monthly",
            "commercial": "car_commercial",
        },
    },
    "lcv": {
        "label": "LCV (Light Commercial)",
        "fields": {
            "single": "lcv_single",
            "return": "lcv_return",
            "monthly": "lcv_monthly",
            "commercial": "lcv_commercial",
        },
    },
    "bus_truck": {
        "label": "Bus / Truck (2-Axle)",
        "fields": {
            "single": "bus_truck_single",
            "return": "bus_truck_return",
            "monthly": "bus_truck_monthly",
            "commercial": "bus_truck_commercial",
        },
    },
    "multiaxle_3_axle": {
        "label": "3-Axle Commercial",
        "fields": {
            "single": "multiaxle_3_axle_single",
            "return": "multiaxle_3_axle_return",
            "monthly": "multiaxle_3_axle_monthly",
            "commercial": "multiaxle_3_axle_commercial",
        },
    },
    "axle_4_to_6": {
        "label": "4 to 6 Axle",
        "fields": {
            "single": "axle_4_to_6_single",
            "return": "axle_4_to_6_return",
            "monthly": "axle_4_to_6_monthly",
            "commercial": "axle_4_to_6_commercial",
        },
    },
    "axle_7_plus": {
        "label": "7+ Axle",
        "fields": {
            "single": "axle_7_plus_single",
            "return": "axle_7_plus_return",
            "monthly": "axle_7_plus_monthly",
            "commercial": "axle_7_plus_commercial",
        },
    },
    "hcm_eme": {
        "label": "HCM / EME",
        "fields": {
            "single": "hcm_eme_single",
            "return": "hcm_eme_return",
            "monthly": "hcm_eme_monthly",
            "commercial": "hcm_eme_commercial",
        },
    },
}

TRIP_TYPES: dict[str, str] = {
    "single": "Single Journey",
    "return": "Return (Within 24h)",
    "monthly": "Monthly Pass",
    "commercial": "Commercial (Local District)",
}

_NUM_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")


def _clean_text(val: Any) -> str | None:
    if val is None:
        return None
    text = html.unescape(str(val)).replace("\xa0", " ").strip()
    return text if text else None


def parse_coordinate_pair(raw_lat: Any, raw_lon: Any) -> tuple[float, float] | None:
    """Parse and validate India GPS coordinates, handling upstream NHAI formatting quirks."""
    if raw_lat is None or raw_lon is None:
        return None
    lat_str = str(raw_lat).strip()
    lon_str = str(raw_lon).strip()

    # Handle explicit N/S/E/W suffixes (e.g. Bhaguwala Toll: "78.181175 E", "29.856345 N")
    m_lat = _NUM_RE.search(lat_str)
    m_lon = _NUM_RE.search(lon_str)
    if not m_lat or not m_lon:
        return None

    lat = float(m_lat.group(0))
    lon = float(m_lon.group(0))

    if ("E" in lat_str.upper() or "W" in lat_str.upper()) and (
        "N" in lon_str.upper() or "S" in lon_str.upper()
    ):
        lat, lon = lon, lat
    elif 68.0 <= lat <= 98.0 and 6.0 <= lon <= 38.0:
        lat, lon = lon, lat

    # Reject identical lat==lon corruption (e.g. 17.702725, 17.702725) and out-of-India points.
    if abs(lat - lon) < 1e-4:
        return None
    if not (6.0 <= lat <= 38.0 and 68.0 <= lon <= 98.0):
        return None
    return (lat, lon)


def parse_rate(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance between two WGS84 points in meters."""
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2.0 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def _point_to_segment_m(
    plat: float,
    plon: float,
    alat: float,
    alon: float,
    blat: float,
    blon: float,
) -> tuple[float, float]:
    """Distance in meters from point P to segment AB and fraction t in [0, 1].

    Uses an equirectangular local tangent projection centered at segment midpoint,
    which is accurate to <0.1% at highway segment scales.
    """
    ref_lat = math.radians((alat + blat) * 0.5)
    cos_lat = math.cos(ref_lat)
    m_per_deg_lat = 111_320.0
    m_per_deg_lon = 111_320.0 * cos_lat

    ax = (alon - alon) * m_per_deg_lon
    ay = (alat - alat) * m_per_deg_lat
    bx = (blon - alon) * m_per_deg_lon
    by = (blat - alat) * m_per_deg_lat
    px = (plon - alon) * m_per_deg_lon
    py = (plat - alat) * m_per_deg_lat

    dx = bx - ax
    dy = by - ay
    seg_len_sq = dx * dx + dy * dy
    if seg_len_sq <= 1e-9:
        return math.hypot(px, py), 0.0

    t = max(0.0, min(1.0, (px * dx + py * dy) / seg_len_sq))
    proj_x = ax + t * dx
    proj_y = ay + t * dy
    return math.hypot(px - proj_x, py - proj_y), t


@dataclass(frozen=True)
class IndexedPlaza:
    idx: int
    lat: float
    lon: float
    raw: dict[str, Any]


class TollDataset:
    """In-memory spatial index and pricing lookup over Indian toll plazas."""

    def __init__(self, json_path: Path) -> None:
        self.json_path = json_path
        raw_records = json.loads(json_path.read_text(encoding="utf-8"))
        self.plazas: list[IndexedPlaza] = []
        self.skipped_coords: list[str] = []

        for idx, rec in enumerate(raw_records):
            cleaned = dict(rec)
            for key in (
                "tollplaza_name",
                "state_name",
                "nh_no",
                "route_chainage",
                "location",
                "project_type",
                "concessions",
                "contractor_name",
                "two_wheeler_status",
            ):
                if key in cleaned:
                    cleaned[key] = _clean_text(cleaned.get(key))

            coords = parse_coordinate_pair(cleaned.get("latitude"), cleaned.get("longitude"))
            if coords is None:
                self.skipped_coords.append(str(cleaned.get("tollplaza_name") or idx))
                continue
            lat, lon = coords
            cleaned["latitude"] = round(lat, 6)
            cleaned["longitude"] = round(lon, 6)
            self.plazas.append(IndexedPlaza(idx=idx, lat=lat, lon=lon, raw=cleaned))

        self.total_records = len(raw_records)

    def stats(self) -> dict[str, Any]:
        nhai_count = sum(1 for p in self.plazas if p.raw.get("data_source") == "nhai_rajmargyatra_live")
        state_count = sum(1 for p in self.plazas if p.raw.get("data_source") == "state_highway_netc")
        return {
            "total_records": self.total_records,
            "indexed_plazas": len(self.plazas),
            "skipped_invalid_coords": len(self.skipped_coords),
            "nhai_live": nhai_count,
            "state_netc": state_count,
            "vehicle_classes": {k: v["label"] for k, v in VEHICLE_CLASSES.items()},
            "trip_types": TRIP_TYPES,
            "fuel_defaults": DEFAULT_FUEL_PRICES,
        }

    def search_plazas(self, query: str = "", state: str = "", limit: int = 300) -> list[dict[str, Any]]:
        q = query.strip().lower()
        st = state.strip().upper()
        results: list[dict[str, Any]] = []
        for p in self.plazas:
            r = p.raw
            if st and (r.get("state_name") or "").upper() != st:
                continue
            if q:
                hay = " ".join(
                    str(r.get(k) or "")
                    for k in ("tollplaza_name", "state_name", "nh_no", "route_chainage", "tollplaza_code")
                ).lower()
                if q not in hay:
                    continue
            results.append(
                {
                    "tollplaza_id": r.get("tollplaza_id"),
                    "tollplaza_code": r.get("tollplaza_code"),
                    "name": r.get("tollplaza_name"),
                    "state": r.get("state_name"),
                    "nh_no": r.get("nh_no"),
                    "lat": p.lat,
                    "lon": p.lon,
                    "car_single": parse_rate(r.get("car_single")),
                    "data_source": r.get("data_source"),
                    "data_confidence": r.get("data_confidence"),
                }
            )
            if len(results) >= limit:
                break
        return results

    def match_route(
        self,
        polyline_lon_lat: list[list[float]],
        vehicle_class: str = "car",
        trip_type: str = "single",
        buffer_m: float = 150.0,
    ) -> dict[str, Any]:
        """Match toll plazas within buffer_m of an OSRM GeoJSON polyline ([lon, lat])."""
        if vehicle_class not in VEHICLE_CLASSES:
            raise ValueError(f"Unknown vehicle_class: {vehicle_class}")
        if trip_type not in TRIP_TYPES:
            raise ValueError(f"Unknown trip_type: {trip_type}")
        if len(polyline_lon_lat) < 2:
            return {"plazas": [], "summary": {}}

        # Build cumulative route distances in km at each vertex
        cum_km = [0.0]
        min_lat = 90.0
        max_lat = -90.0
        min_lon = 180.0
        max_lon = -180.0
        for i, pt in enumerate(polyline_lon_lat):
            lon, lat = float(pt[0]), float(pt[1])
            min_lat = min(min_lat, lat)
            max_lat = max(max_lat, lat)
            min_lon = min(min_lon, lon)
            max_lon = max(max_lon, lon)
            if i > 0:
                prev_lon, prev_lat = float(polyline_lon_lat[i - 1][0]), float(polyline_lon_lat[i - 1][1])
                cum_km.append(cum_km[-1] + haversine_m(prev_lat, prev_lon, lat, lon) / 1000.0)

        # Bounding-box prefilter (+ ~0.02 deg padding)
        pad_deg = max(0.02, buffer_m / 111_320.0 + 0.005)
        candidates = [
            p
            for p in self.plazas
            if (min_lat - pad_deg) <= p.lat <= (max_lat + pad_deg)
            and (min_lon - pad_deg) <= p.lon <= (max_lon + pad_deg)
        ]

        rate_field = VEHICLE_CLASSES[vehicle_class]["fields"][trip_type]
        matched: list[dict[str, Any]] = []

        for p in candidates:
            best_dist = float("inf")
            best_route_km = 0.0
            for i in range(len(polyline_lon_lat) - 1):
                alon, alat = float(polyline_lon_lat[i][0]), float(polyline_lon_lat[i][1])
                blon, blat = float(polyline_lon_lat[i + 1][0]), float(polyline_lon_lat[i + 1][1])
                # Quick segment bbox check
                if p.lat < min(alat, blat) - pad_deg or p.lat > max(alat, blat) + pad_deg:
                    continue
                if p.lon < min(alon, blon) - pad_deg or p.lon > max(alon, blon) + pad_deg:
                    continue
                dist_m, t = _point_to_segment_m(p.lat, p.lon, alat, alon, blat, blon)
                if dist_m < best_dist:
                    best_dist = dist_m
                    seg_km = cum_km[i + 1] - cum_km[i]
                    best_route_km = cum_km[i] + t * seg_km

            if best_dist <= buffer_m:
                r = p.raw
                rate = parse_rate(r.get(rate_field))
                # Fallback to single rate * 2 if return rate is missing? No — stay truthful and surface None.
                car_single = parse_rate(r.get("car_single"))
                is_closed_loop = (
                    "close loop" in (r.get("tollplaza_name") or "").lower()
                    or "close loop" in (r.get("tollable_length_km") or "").lower()
                    or "closed loop" in (r.get("concessions") or "").lower()
                )
                if rate is None and is_closed_loop:
                    rate_status = "closed_loop_zero"
                elif rate is None:
                    rate_status = "missing"
                elif rate == 0 and vehicle_class == "two_wheeler" and r.get("data_source") == "nhai_rajmargyatra_live":
                    rate_status = "exempt_2w"
                elif rate == 0 and is_closed_loop:
                    rate_status = "closed_loop_zero"
                elif rate == 0:
                    rate_status = "zero"
                else:
                    rate_status = "priced"

                matched.append(
                    {
                        "tollplaza_id": r.get("tollplaza_id"),
                        "tollplaza_code": r.get("tollplaza_code"),
                        "name": r.get("tollplaza_name"),
                        "state": r.get("state_name"),
                        "nh_no": r.get("nh_no"),
                        "route_chainage": r.get("route_chainage"),
                        "location": r.get("location"),
                        "lat": p.lat,
                        "lon": p.lon,
                        "route_km": round(best_route_km, 2),
                        "offset_m": round(best_dist, 1),
                        "rate": rate,
                        "rate_field": rate_field,
                        "rate_status": rate_status,
                        "car_single": car_single,
                        "project_type": r.get("project_type"),
                        "fee_effective_date": r.get("fee_effective_date"),
                        "concessions": r.get("concessions"),
                        "two_wheeler_status": r.get("two_wheeler_status"),
                        "data_source": r.get("data_source"),
                        "data_confidence": r.get("data_confidence"),
                    }
                )

        matched.sort(key=lambda x: (x["route_km"], x["offset_m"]))

        # Deduplicate ultra-close dual-carriageway entries at the same km (<120m apart along route with same name)
        deduped: list[dict[str, Any]] = []
        for item in matched:
            if deduped:
                prev = deduped[-1]
                same_name = (prev["name"] or "").strip().lower() == (item["name"] or "").strip().lower()
                if same_name and abs(item["route_km"] - prev["route_km"]) < 0.5:
                    if item["offset_m"] < prev["offset_m"]:
                        deduped[-1] = item
                    continue
            deduped.append(item)

        total_toll = sum(m["rate"] for m in deduped if m["rate"] is not None)
        missing_rate_count = sum(1 for m in deduped if m["rate"] is None)
        closed_loop_zero_count = sum(1 for m in deduped if m["rate_status"] == "closed_loop_zero")

        return {
            "plazas": deduped,
            "summary": {
                "matched_count": len(deduped),
                "priced_count": sum(1 for m in deduped if m["rate"] is not None and m["rate"] > 0),
                "missing_rate_count": missing_rate_count,
                "closed_loop_zero_count": closed_loop_zero_count,
                "total_toll_inr": round(total_toll, 2),
                "vehicle_class": vehicle_class,
                "vehicle_label": VEHICLE_CLASSES[vehicle_class]["label"],
                "trip_type": trip_type,
                "trip_label": TRIP_TYPES[trip_type],
            },
        }


def compute_fuel_cost(
    distance_km: float,
    fuel_type: str = "petrol",
    mileage: float | None = None,
    fuel_price: float | None = None,
) -> dict[str, Any]:
    """Compute fuel/energy consumption and cost for a given distance."""
    spec = DEFAULT_FUEL_PRICES.get(fuel_type, DEFAULT_FUEL_PRICES["petrol"])
    eff_mileage = mileage if mileage and mileage > 0 else spec["default_mileage"]
    eff_price = fuel_price if fuel_price is not None and fuel_price >= 0 else spec["default_price"]
    units_used = distance_km / eff_mileage
    fuel_cost = units_used * eff_price
    return {
        "fuel_type": fuel_type,
        "fuel_label": spec["label"],
        "mileage": round(eff_mileage, 2),
        "mileage_unit": spec["mileage_unit"],
        "fuel_price": round(eff_price, 2),
        "price_unit": spec["unit"],
        "units_consumed": round(units_used, 2),
        "fuel_cost_inr": round(fuel_cost, 2),
    }
