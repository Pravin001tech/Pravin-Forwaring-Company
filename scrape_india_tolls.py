#!/usr/bin/env python3
"""Live scraper for all Indian highway toll plazas, coordinates, and vehicle-class rates.

Sources:
1. Official NHAI Rajmargyatra API (live):
   - POST https://rajmargyatra.nhai.gov.in/nhai/api/getTollplazaName
   - POST https://rajmargyatra.nhai.gov.in/nhai/api/getTollplazaDetails
2. Supplementary State Highway & Expressways (NETC + curated overrides from
   ForceGT/india-toll-plazas, optional, enabled by default).
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import http.client
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

NHAI_API_BASE = "https://rajmargyatra.nhai.gov.in/nhai/api"
NHAI_REFERER = "https://rajmargyatra.nhai.gov.in/ataglance"

FORCEGT_RAW_BASE = (
    "https://raw.githubusercontent.com/ForceGT/india-toll-plazas/main/data/sources"
)
STATE_HIGHWAYS_URL = f"{FORCEGT_RAW_BASE}/state_highways.json"
EXPRESSWAY_OVERRIDES_URL = f"{FORCEGT_RAW_BASE}/curated/expressway_rates.json"
RAJASTHAN_OVERRIDES_URL = f"{FORCEGT_RAW_BASE}/curated/state_rates/rajasthan__rsha.json"

COMMON_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/plain, */*",
    "Referer": NHAI_REFERER,
    "Origin": "https://rajmargyatra.nhai.gov.in",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
}

# Ordered output schema shared across JSON and CSV deliverables.
CSV_COLUMNS = [
    "tollplaza_id",
    "tollplaza_code",
    "tollplaza_name",
    "state_name",
    "nh_no",
    "route_chainage",
    "location",
    "tollable_length_km",
    "latitude",
    "longitude",
    "active",
    "project_type",
    "project_lanes",
    "toll_lanes",
    "fee_effective_date",
    "next_rate_revision_date",
    "rate_valid_until",
    "entry_date",
    "gazette_notification_doc",
    "rate_revision_order_doc",
    "newspaper_publication_doc",
    "two_wheeler_single",
    "two_wheeler_status",
    "car_single",
    "car_return",
    "car_monthly",
    "car_commercial",
    "lcv_single",
    "lcv_return",
    "lcv_monthly",
    "lcv_commercial",
    "bus_truck_single",
    "bus_truck_return",
    "bus_truck_monthly",
    "bus_truck_commercial",
    "multiaxle_3_axle_single",
    "multiaxle_3_axle_return",
    "multiaxle_3_axle_monthly",
    "multiaxle_3_axle_commercial",
    "axle_4_to_6_single",
    "axle_4_to_6_return",
    "axle_4_to_6_monthly",
    "axle_4_to_6_commercial",
    "axle_7_plus_single",
    "axle_7_plus_return",
    "axle_7_plus_monthly",
    "axle_7_plus_commercial",
    "hcm_eme_single",
    "hcm_eme_return",
    "hcm_eme_monthly",
    "hcm_eme_commercial",
    "concessions",
    "contractor_name",
    "incharge_name",
    "incharge_contact",
    "helpline_crane",
    "helpline_ambulance",
    "helpline_patrol",
    "emergency_services",
    "nearest_police_station",
    "nearest_hospitals",
    "data_source",
    "data_confidence",
    "rate_source",
    "scraped_at",
]

# Maps ForceGT curated override rate keys -> our normalized schema keys.
CURATED_RATE_FIELD_MAP = {
    "car_single": "car_single",
    "car_return": "car_return",
    "car_monthly": "car_monthly",
    "car_commercial": "car_commercial",
    "lcv_single": "lcv_single",
    "lcv_return": "lcv_return",
    "lcv_monthly": "lcv_monthly",
    "lcv_commercial": "lcv_commercial",
    "bus_single": "bus_truck_single",
    "bus_return": "bus_truck_return",
    "bus_monthly": "bus_truck_monthly",
    "bus_commercial": "bus_truck_commercial",
    "multiaxle_single": "multiaxle_3_axle_single",
    "multiaxle_return": "multiaxle_3_axle_return",
    "multiaxle_monthly": "multiaxle_3_axle_monthly",
    "multiaxle_commercial": "multiaxle_3_axle_commercial",
    "axle_4_6_single": "axle_4_to_6_single",
    "axle_4_6_return": "axle_4_to_6_return",
    "axle_4_6_monthly": "axle_4_to_6_monthly",
    "axle_4_6_commercial": "axle_4_to_6_commercial",
    "axle_7_plus_single": "axle_7_plus_single",
    "axle_7_plus_return": "axle_7_plus_return",
    "axle_7_plus_monthly": "axle_7_plus_monthly",
    "axle_7_plus_commercial": "axle_7_plus_commercial",
    "hcm_single": "hcm_eme_single",
    "hcm_return": "hcm_eme_return",
    "hcm_monthly": "hcm_eme_monthly",
    "hcm_commercial": "hcm_eme_commercial",
}


_THREAD_LOCAL = threading.local()


def _get_https_conn(host: str, timeout: int) -> http.client.HTTPSConnection:
    conns = getattr(_THREAD_LOCAL, "conns", None)
    if conns is None:
        conns = {}
        _THREAD_LOCAL.conns = conns
    conn = conns.get(host)
    if conn is None:
        conn = http.client.HTTPSConnection(host, timeout=timeout)
        conns[host] = conn
    return conn


def _reset_https_conn(host: str) -> None:
    conns = getattr(_THREAD_LOCAL, "conns", None)
    if conns and host in conns:
        try:
            conns[host].close()
        except Exception:  # noqa: BLE001
            pass
        del conns[host]


def http_json(
    url: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: int = 15,
    retries: int = 3,
) -> Any:
    """Execute an HTTP request returning parsed JSON, using keep-alive for HTTPS."""
    parsed = urllib.parse.urlparse(url)
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_headers = dict(COMMON_HEADERS)
    if headers:
        req_headers.update(headers)
    if method == "GET":
        req_headers.pop("Content-Type", None)

    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            if parsed.scheme == "https" and parsed.netloc == "rajmargyatra.nhai.gov.in":
                path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
                conn = _get_https_conn(parsed.netloc, timeout)
                conn.request(method, path, body=data, headers=req_headers)
                resp = conn.getresponse()
                raw = resp.read()
                if resp.status >= 400:
                    raise urllib.error.HTTPError(url, resp.status, resp.reason, resp.headers, None)
                return json.loads(raw.decode("utf-8"))
            req = urllib.request.Request(
                url, data=data, headers=req_headers, method=method
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (
            urllib.error.URLError,
            urllib.error.HTTPError,
            http.client.HTTPException,
            OSError,
            TimeoutError,
            json.JSONDecodeError,
        ) as exc:
            last_err = exc
            if parsed.netloc == "rajmargyatra.nhai.gov.in":
                _reset_https_conn(parsed.netloc)
            if attempt < retries - 1:
                time.sleep(0.5 * (2**attempt))
    raise RuntimeError(f"Request failed after {retries} attempts for {url}: {last_err}")


def clean_str(val: Any) -> str | None:
    """Normalize blank strings and HTML nbsp placeholders to None."""
    if val is None:
        return None
    if isinstance(val, bool):
        return str(val).lower()
    text = str(val).replace("\xa0", " ").replace("&nbsp;", " ").strip()
    return text if text != "" else None


STATE_NAME_ALIASES = {
    "ANDHRAPRADESH": "ANDHRA PRADESH",
    "ARUNACHALPRADESH": "ARUNACHAL PRADESH",
    "HIMACHALPRADESH": "HIMACHAL PRADESH",
    "JAMMUANDKASHMIR": "JAMMU AND KASHMIR",
    "MADHYAPRADESH": "MADHYA PRADESH",
    "TAMILNADU": "TAMIL NADU",
    "UTTARPRADESH": "UTTAR PRADESH",
    "WESTBENGAL": "WEST BENGAL",
}


def normalize_state_name(val: Any) -> str | None:
    """Normalize state names so NHAI and state-highway records use consistent labels."""
    text = clean_str(val)
    if text is None:
        return None
    upper = text.upper()
    return STATE_NAME_ALIASES.get(upper, upper)


def fetch_nhai_plaza_list() -> list[dict[str, Any]]:
    """Fetch the live master list of NHAI toll plaza IDs and names."""
    res = http_json(f"{NHAI_API_BASE}/getTollplazaName", method="POST", payload={})
    if res.get("resultCode") != 200 or not isinstance(res.get("payload"), list):
        raise RuntimeError(f"Unexpected getTollplazaName response: {res}")
    return res["payload"]


def fetch_nhai_plaza_detail(plaza_id: int) -> dict[str, Any] | None:
    """Fetch complete details and tariff matrix for a single NHAI toll plaza."""
    res = http_json(
        f"{NHAI_API_BASE}/getTollplazaDetails",
        method="POST",
        payload={"tollplaza_id": plaza_id},
    )
    payload = res.get("payload")
    if res.get("resultCode") == 200 and isinstance(payload, list) and payload:
        return payload[0]
    return None


def normalize_nhai_record(raw: dict[str, Any], scraped_at: str) -> dict[str, Any]:
    """Normalize a raw NHAI getTollplazaDetails object into the unified schema."""
    return {
        "tollplaza_id": raw.get("tollplaza_id"),
        "tollplaza_code": clean_str(raw.get("tollplaza_code")),
        "tollplaza_name": clean_str(raw.get("tollplaza_name")),
        "state_name": normalize_state_name(raw.get("state_name")),
        "nh_no": clean_str(raw.get("nh_no")),
        "route_chainage": clean_str(raw.get("Chainage")),
        "location": clean_str(raw.get("Location")),
        "tollable_length_km": clean_str(raw.get("TollableLength")),
        "latitude": clean_str(raw.get("latitude")),
        "longitude": clean_str(raw.get("longitude")),
        "active": bool(raw.get("active")) if raw.get("active") is not None else None,
        "project_type": clean_str(raw.get("TypeOfProject")),
        "project_lanes": clean_str(raw.get("Project_Lane")),
        "toll_lanes": clean_str(raw.get("Toll_Lane")),
        "fee_effective_date": clean_str(raw.get("DtEffectiveRates")),
        "next_rate_revision_date": clean_str(raw.get("DtRateRevision")),
        "rate_valid_until": None,
        "entry_date": clean_str(raw.get("entry_date")),
        "gazette_notification_doc": clean_str(raw.get("gazette_notification")),
        "rate_revision_order_doc": clean_str(raw.get("rate_revision_order")),
        "newspaper_publication_doc": clean_str(raw.get("newspaper_publication")),
        # Under NHAI Fee Rules 2008, two-wheelers are exempt from toll on National Highways.
        "two_wheeler_single": "0",
        "two_wheeler_status": "Exempt on NHAI National Highways",
        "car_single": clean_str(raw.get("CarRate_single")),
        "car_return": clean_str(raw.get("CarRate_multi")),
        "car_monthly": clean_str(raw.get("CarRate_mth")),
        "car_commercial": clean_str(raw.get("CarRate_comm_reg")),
        "lcv_single": clean_str(raw.get("LCVRate_single")),
        "lcv_return": clean_str(raw.get("LCVRate_multi")),
        "lcv_monthly": clean_str(raw.get("LCVRate_Mth")),
        "lcv_commercial": clean_str(raw.get("LCVRate_comm_reg")),
        "bus_truck_single": clean_str(raw.get("BusRate_single")),
        "bus_truck_return": clean_str(raw.get("BusRate_multi")),
        "bus_truck_monthly": clean_str(raw.get("BusRate_Mth")),
        "bus_truck_commercial": clean_str(raw.get("BusRate_comm_reg")),
        "multiaxle_3_axle_single": clean_str(raw.get("MultiAxleRate_single")),
        "multiaxle_3_axle_return": clean_str(raw.get("MultiAxleRate_multi")),
        "multiaxle_3_axle_monthly": clean_str(raw.get("MultiAxleRate_Mth")),
        "multiaxle_3_axle_commercial": clean_str(raw.get("MultiAxleRate_comm_reg")),
        "axle_4_to_6_single": clean_str(raw.get("FourToSixExel_Single")),
        "axle_4_to_6_return": clean_str(raw.get("FourToSixExel_Return")),
        "axle_4_to_6_monthly": clean_str(raw.get("FourToSixExel_Monthly")),
        "axle_4_to_6_commercial": clean_str(raw.get("FourToSixExel_comm_reg")),
        "axle_7_plus_single": clean_str(raw.get("SevenOrmoreExel_Single")),
        "axle_7_plus_return": clean_str(raw.get("SevenOrmoreExel_Return")),
        "axle_7_plus_monthly": clean_str(raw.get("SevenOrmoreExel_Monthly")),
        "axle_7_plus_commercial": clean_str(raw.get("SevenOrmoreExel_comm_reg")),
        "hcm_eme_single": clean_str(raw.get("HCM_EME_Single")),
        "hcm_eme_return": clean_str(raw.get("HCM_EME_Return")),
        "hcm_eme_monthly": clean_str(raw.get("hcm_eme_monthly")),
        "hcm_eme_commercial": clean_str(raw.get("hcm_eme_comm_reg")),
        "concessions": clean_str(raw.get("concessions")),
        "contractor_name": clean_str(raw.get("omtcontractorname")),
        "incharge_name": clean_str(raw.get("inchargename")),
        "incharge_contact": clean_str(raw.get("inchargecontactdetail")),
        "helpline_crane": clean_str(raw.get("helplinenumber_crane")),
        "helpline_ambulance": clean_str(raw.get("helplinenumber_ambulance")),
        "helpline_patrol": clean_str(raw.get("helplinenumber_routepetrol")),
        "emergency_services": clean_str(raw.get("Emergency_Services")),
        "nearest_police_station": clean_str(raw.get("NearestPoliceStationName")),
        "nearest_hospitals": clean_str(raw.get("NearestHospitals")),
        "data_source": "nhai_rajmargyatra_live",
        "data_confidence": "complete",
        "rate_source": "https://rajmargyatra.nhai.gov.in/nhai/api/getTollplazaDetails",
        "scraped_at": scraped_at,
    }


def normalize_state_record(raw: dict[str, Any], scraped_at: str) -> dict[str, Any]:
    """Normalize a supplementary state-highway/NETC plaza record into the unified schema."""
    return {
        "tollplaza_id": raw.get("tollplaza_id"),
        "tollplaza_code": clean_str(raw.get("tollplaza_code")),
        "tollplaza_name": clean_str(raw.get("tollplaza_name")),
        "state_name": normalize_state_name(raw.get("state_name")),
        "nh_no": clean_str(raw.get("nh_no")),
        "route_chainage": clean_str(raw.get("chainage")),
        "location": clean_str(raw.get("location")),
        "tollable_length_km": clean_str(raw.get("tollable_length")),
        "latitude": clean_str(raw.get("latitude")),
        "longitude": clean_str(raw.get("longitude")),
        "active": bool(raw.get("active")) if raw.get("active") is not None else None,
        "project_type": clean_str(raw.get("project_type")),
        "project_lanes": clean_str(raw.get("project_lanes")),
        "toll_lanes": clean_str(raw.get("toll_lanes")),
        "fee_effective_date": clean_str(raw.get("rate_effective_date")),
        "next_rate_revision_date": clean_str(raw.get("rate_revision_date")),
        "rate_valid_until": clean_str(raw.get("rate_valid_until")),
        "entry_date": None,
        "gazette_notification_doc": None,
        "rate_revision_order_doc": None,
        "newspaper_publication_doc": None,
        "two_wheeler_single": None,
        "two_wheeler_status": "Varies by state/expressway (not published in NETC feed)",
        "car_single": clean_str(raw.get("car_single")),
        "car_return": clean_str(raw.get("car_return")),
        "car_monthly": clean_str(raw.get("car_monthly")),
        "car_commercial": clean_str(raw.get("car_commercial")),
        "lcv_single": clean_str(raw.get("lcv_single")),
        "lcv_return": clean_str(raw.get("lcv_return")),
        "lcv_monthly": clean_str(raw.get("lcv_monthly")),
        "lcv_commercial": clean_str(raw.get("lcv_commercial")),
        "bus_truck_single": clean_str(raw.get("bus_single")),
        "bus_truck_return": clean_str(raw.get("bus_return")),
        "bus_truck_monthly": clean_str(raw.get("bus_monthly")),
        "bus_truck_commercial": clean_str(raw.get("bus_commercial")),
        "multiaxle_3_axle_single": clean_str(raw.get("multiaxle_single")),
        "multiaxle_3_axle_return": clean_str(raw.get("multiaxle_return")),
        "multiaxle_3_axle_monthly": clean_str(raw.get("multiaxle_monthly")),
        "multiaxle_3_axle_commercial": clean_str(raw.get("multiaxle_commercial")),
        "axle_4_to_6_single": clean_str(raw.get("axle_4_6_single")),
        "axle_4_to_6_return": clean_str(raw.get("axle_4_6_return")),
        "axle_4_to_6_monthly": clean_str(raw.get("axle_4_6_monthly")),
        "axle_4_to_6_commercial": clean_str(raw.get("axle_4_6_commercial")),
        "axle_7_plus_single": clean_str(raw.get("axle_7_plus_single")),
        "axle_7_plus_return": clean_str(raw.get("axle_7_plus_return")),
        "axle_7_plus_monthly": clean_str(raw.get("axle_7_plus_monthly")),
        "axle_7_plus_commercial": clean_str(raw.get("axle_7_plus_commercial")),
        "hcm_eme_single": clean_str(raw.get("hcm_single")),
        "hcm_eme_return": clean_str(raw.get("hcm_return")),
        "hcm_eme_monthly": clean_str(raw.get("hcm_monthly")),
        "hcm_eme_commercial": clean_str(raw.get("hcm_commercial")),
        "concessions": clean_str(raw.get("concessions_info")),
        "contractor_name": clean_str(raw.get("contractor_name")),
        "incharge_name": clean_str(raw.get("incharge_name")),
        "incharge_contact": clean_str(raw.get("incharge_contact")),
        "helpline_crane": clean_str(raw.get("helpline_crane")),
        "helpline_ambulance": clean_str(raw.get("helpline_ambulance")),
        "helpline_patrol": clean_str(raw.get("helpline_patrol")),
        "emergency_services": clean_str(raw.get("emergency_services")),
        "nearest_police_station": clean_str(raw.get("nearest_police_station")),
        "nearest_hospitals": clean_str(raw.get("nearest_hospitals")),
        "data_source": "state_highway_netc",
        "data_confidence": clean_str(raw.get("data_confidence")) or "partial",
        "rate_source": clean_str(raw.get("rate_source")) or STATE_HIGHWAYS_URL,
        "scraped_at": scraped_at,
    }


def apply_curated_overrides(
    records: list[dict[str, Any]],
    overrides: dict[str, dict[str, Any]],
) -> int:
    """Apply authoritative curated rate overrides keyed by code:<code_> or id:<id>."""
    applied = 0
    for rec in records:
        code_key = f"code:{rec['tollplaza_code']}" if rec.get("tollplaza_code") else None
        id_key = f"id:{rec['tollplaza_id']}" if rec.get("tollplaza_id") is not None else None
        cur = overrides.get(code_key) or overrides.get(id_key)
        if not cur:
            continue
        for src_field, val in (cur.get("rates") or {}).items():
            dst_field = CURATED_RATE_FIELD_MAP.get(src_field)
            if dst_field:
                rec[dst_field] = clean_str(val)
        rec["data_confidence"] = "verified"
        if cur.get("rate_source") or cur.get("source_url"):
            rec["rate_source"] = cur.get("rate_source") or cur.get("source_url")
        if cur.get("rate_effective_date"):
            rec["fee_effective_date"] = cur["rate_effective_date"]
        if cur.get("rate_valid_until"):
            rec["rate_valid_until"] = cur["rate_valid_until"]
        applied += 1
    return applied


COMPACT_CSV_MAPPING = [
    ("Plaza_Name", "tollplaza_name"),
    ("State", "state_name"),
    ("NH_No", "nh_no"),
    ("Latitude", "latitude"),
    ("Longitude", "longitude"),
    ("Car_Single", "car_single"),
    ("Car_Return", "car_return"),
    ("LCV_Single", "lcv_single"),
    ("Bus_Truck_Single", "bus_truck_single"),
    ("MultiAxle_Single", "multiaxle_3_axle_single"),
]


def write_outputs(records: list[dict[str, Any]], out_dir: Path, stem: str) -> None:
    """Write JSON, full UTF-8 CSV, and compact 10-column CSV for plaza records."""
    json_path = out_dir / f"{stem}.json"
    csv_path = out_dir / f"{stem}.csv"
    compact_csv_path = out_dir / f"{stem}_compact.csv"

    with json_path.open("w", encoding="utf-8") as fh:
        json.dump(records, fh, indent=2, ensure_ascii=False)

    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in records:
            writer.writerow({col: ("" if row.get(col) is None else row.get(col)) for col in CSV_COLUMNS})

    compact_headers = [dst for dst, _ in COMPACT_CSV_MAPPING]
    with compact_csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=compact_headers)
        writer.writeheader()
        for row in records:
            writer.writerow(
                {dst: ("" if row.get(src) is None else row.get(src)) for dst, src in COMPACT_CSV_MAPPING}
            )


def scrape_nhai(workers: int, limit: int | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Fetch live NHAI toll plaza directory and full per-plaza details."""
    plazas = fetch_nhai_plaza_list()
    if limit is not None:
        plazas = plazas[:limit]
    print(f"[NHAI] Found {len(plazas)} toll plazas in Rajmargyatra directory.", flush=True)

    raw_details: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []

    with ThreadPoolExecutor(max_workers=workers) as pool:
        future_map = {
            pool.submit(fetch_nhai_plaza_detail, p["tollplaza_id"]): p
            for p in plazas
        }
        completed = 0
        for fut in as_completed(future_map):
            plaza_meta = future_map[fut]
            completed += 1
            try:
                detail = fut.result()
                if detail:
                    raw_details.append(detail)
                else:
                    failed.append({"tollplaza_id": plaza_meta["tollplaza_id"], "error": "Empty payload"})
            except Exception as exc:  # noqa: BLE001
                failed.append({"tollplaza_id": plaza_meta["tollplaza_id"], "error": str(exc)})
            if completed % 25 == 0 or completed == len(plazas):
                print(
                    f"[NHAI] Progress: {completed}/{len(plazas)} (ok={len(raw_details)}, failed={len(failed)})",
                    flush=True,
                )

    raw_details.sort(key=lambda r: (str(r.get("state_name") or ""), str(r.get("tollplaza_name") or ""), int(r.get("tollplaza_id") or 0)))
    return raw_details, failed


def fetch_supplementary_state_plazas() -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Fetch non-NHAI state highway / NETC plazas and curated expressway/state overrides."""
    state_raw = http_json(STATE_HIGHWAYS_URL, method="GET", headers={"Accept": "application/json"})
    overrides: dict[str, dict[str, Any]] = {}
    for url in (RAJASTHAN_OVERRIDES_URL, EXPRESSWAY_OVERRIDES_URL):
        data = http_json(url, method="GET", headers={"Accept": "application/json"})
        overrides.update(data.get("plazas") or {})
    return state_raw, overrides


def main() -> None:
    parser = argparse.ArgumentParser(description="Scrape live Indian toll plazas and vehicle-class rates.")
    parser.add_argument("--out-dir", type=Path, default=Path("data"), help="Output directory (default: ./data)")
    parser.add_argument("--workers", type=int, default=20, help="Concurrent NHAI detail workers (default: 20)")
    parser.add_argument("--limit", type=int, default=None, help="Optional max NHAI plazas to fetch for testing")
    parser.add_argument("--nhai-only", action="store_true", help="Skip supplementary state highway/NETC plazas")
    parser.add_argument("--nhai-from-raw", action="store_true", help="Reuse cached data/raw/nhai_raw.json instead of re-scraping NHAI")
    args = parser.parse_args()

    out_dir: Path = args.out_dir
    raw_dir = out_dir / "raw"
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_dir.mkdir(parents=True, exist_ok=True)

    scraped_at = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()

    raw_nhai_path = raw_dir / "nhai_raw.json"
    if args.nhai_from_raw and raw_nhai_path.exists():
        with raw_nhai_path.open("r", encoding="utf-8") as fh:
            raw_nhai = json.load(fh)
        print(f"[NHAI] Loaded {len(raw_nhai)} plazas from {raw_nhai_path}", flush=True)
    else:
        raw_nhai, failed_nhai = scrape_nhai(workers=args.workers, limit=args.limit)
        with raw_nhai_path.open("w", encoding="utf-8") as fh:
            json.dump(raw_nhai, fh, indent=2, ensure_ascii=False)
        if failed_nhai:
            with (raw_dir / "nhai_failed.json").open("w", encoding="utf-8") as fh:
                json.dump(failed_nhai, fh, indent=2, ensure_ascii=False)

    nhai_records = [normalize_nhai_record(r, scraped_at) for r in raw_nhai]
    write_outputs(nhai_records, out_dir, "nhai_toll_plazas")
    print(f"[NHAI] Saved {len(nhai_records)} plazas -> {out_dir / 'nhai_toll_plazas.csv'} & .json", flush=True)

    if args.nhai_only:
        return

    state_raw, overrides = fetch_supplementary_state_plazas()
    nhai_codes = {r["tollplaza_code"] for r in nhai_records if r.get("tollplaza_code")}
    nhai_ids = {r["tollplaza_id"] for r in nhai_records if r.get("tollplaza_id") is not None}

    state_records: list[dict[str, Any]] = []
    skipped_dups = 0
    for raw in state_raw:
        code = clean_str(raw.get("tollplaza_code"))
        tid = raw.get("tollplaza_id")
        if (code and code in nhai_codes) or (tid is not None and tid in nhai_ids):
            skipped_dups += 1
            continue
        state_records.append(normalize_state_record(raw, scraped_at))

    all_records = list(nhai_records) + state_records
    overrides_applied = apply_curated_overrides(all_records, overrides)
    all_records.sort(key=lambda r: (str(r.get("state_name") or ""), str(r.get("tollplaza_name") or "")))

    write_outputs(all_records, out_dir, "all_india_toll_plazas")
    print(
        f"[ALL INDIA] Saved {len(all_records)} plazas "
        f"(NHAI={len(nhai_records)}, State/NETC={len(state_records)}, "
        f"deduped={skipped_dups}, curated_overrides={overrides_applied}) "
        f"-> {out_dir / 'all_india_toll_plazas.csv'} & .json"
    )


if __name__ == "__main__":
    main()
