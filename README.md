# India Toll Plazas Dataset & Live Scraper

Live scraper and normalized dataset of Indian highway toll plazas, GPS coordinates, route/chainage metadata, fee dates, notification documents, and per-vehicle-class toll rates.

> **Note on NHAI TIS (`tis.nhai.gov.in`)**: The legacy NHAI Toll Information System portal (`tis.nhai.gov.in`, which previously exposed ~468 plazas) has been replaced by NHAI's **Rajmargyatra** platform (`https://rajmargyatra.nhai.gov.in`). This scraper queries the live Rajmargyatra backend directly.

## Generated Outputs

| File | Records | Description |
|---|---:|---|
| [data/nhai_toll_plazas.csv](file:///c:/Users/pravi/inidian%20toll%20dataset/data/nhai_toll_plazas.csv) / [.json](file:///c:/Users/pravi/inidian%20toll%20dataset/data/nhai_toll_plazas.json) | 1,248 | **Live NHAI National Highway toll plazas** scraped directly from Rajmargyatra (`getTollplazaName` + `getTollplazaDetails`). |
| [data/nhai_toll_plazas_compact.csv](file:///c:/Users/pravi/inidian%20toll%20dataset/data/nhai_toll_plazas_compact.csv) | 1,248 | **Compact 10-column NHAI CSV** (`Plaza_Name`, `State`, `NH_No`, `Latitude`, `Longitude`, `Car_Single`, `Car_Return`, `LCV_Single`, `Bus_Truck_Single`, `MultiAxle_Single`). |
| [data/all_india_toll_plazas.csv](file:///c:/Users/pravi/inidian%20toll%20dataset/data/all_india_toll_plazas.csv) / [.json](file:///c:/Users/pravi/inidian%20toll%20dataset/data/all_india_toll_plazas.json) | 1,713 | **All-India combined dataset**: 1,248 live NHAI plazas + 465 supplementary State Highway / NETC plazas (including curated overrides for closed-loop expressways & RSHA). |
| [data/all_india_toll_plazas_compact.csv](file:///c:/Users/pravi/inidian%20toll%20dataset/data/all_india_toll_plazas_compact.csv) | 1,713 | **Compact 10-column All-India CSV** with the same 10-column schema. |
| [data/raw/nhai_raw.json](file:///c:/Users/pravi/inidian%20toll%20dataset/data/raw/nhai_raw.json) | 1,248 | Unmodified raw JSON payloads returned by the NHAI Rajmargyatra API. |

## Vehicle Classes & Pricing Coverage

Every vehicle class includes up to 4 journey/pass tiers (`_single`, `_return`, `_monthly`, `_commercial` in INR):

| Column Prefix | Vehicle Class | NHAI Coverage (1,248) | Notes |
|---|---|---:|---|
| `two_wheeler_single` | 2-Wheeler | 1,248 (`"0"`) | Two-wheelers are toll-exempt on NHAI National Highways under the National Highways Fee Rules, 2008. State/expressway rules vary (`null` where unpublished in NETC feed). |
| `car_*` | Car / Jeep / Van | 1,160 | Live NHAI rates + state/curated car rates (`1,354` total in combined file). |
| `lcv_*` | LCV (Light Commercial Vehicle) | 1,096 | Complete Single, Return, Monthly, Commercial rates for live NHAI plazas. |
| `bus_truck_*` | Bus / Truck | 1,096 | Complete Single, Return, Monthly, Commercial rates for live NHAI plazas. |
| `multiaxle_3_axle_*` | 3-Axle / Multi-Axle | 1,096 | Complete Single, Return, Monthly, Commercial rates for live NHAI plazas. |
| `axle_4_to_6_*` | 4 to 6 Axle | 1,096 | Complete Single, Return, Monthly, Commercial rates for live NHAI plazas. |
| `axle_7_plus_*` | 7 or More Axle | 1,096 | Complete Single, Return, Monthly, Commercial rates for live NHAI plazas. |
| `hcm_eme_*` | HCM / EME | 1,095 | Heavy Construction Machinery / Earth Moving Equipment. |

*(88 NHAI plazas currently return `null` tariff amounts in the live NHAI API—for example newly onboarded or zero-fee plazas.)*

## Key Metadata Fields

- **Identity & Route**: `tollplaza_id`, `tollplaza_code`, `tollplaza_name`, `state_name`, `nh_no`, `route_chainage`, `location`, `tollable_length_km`
- **Coordinates**: `latitude`, `longitude` (`1,245/1,248` NHAI and `1,708/1,713` combined records have numeric coordinates inside India's bounding box; 3 NHAI records contain upstream NHAI string/swapped coordinate anomalies and 2 state records lack coordinates)
- **Dates & Notifications**: `fee_effective_date` (`DtEffectiveRates`), `next_rate_revision_date` (`DtRateRevision`), `rate_valid_until`, `entry_date`, `gazette_notification_doc`, `rate_revision_order_doc`, `newspaper_publication_doc`
- **Project & Operations**: `active`, `project_type`, `project_lanes`, `toll_lanes`, `concessions`, `contractor_name`, `incharge_name`, `incharge_contact`, `helpline_crane`, `helpline_ambulance`, `helpline_patrol`, `emergency_services`
- **Provenance**: `data_source` (`nhai_rajmargyatra_live` or `state_highway_netc`), `data_confidence`, `rate_source`, `scraped_at`

## Running the Scraper

Requires Python 3.10+ (standard library only, no external packages):

```bash
# Full live scrape (NHAI + State Highway/NETC merge)
python scrape_india_tolls.py

# Live NHAI plazas only
python scrape_india_tolls.py --nhai-only

# Rebuild normalized CSV/JSON using cached data/raw/nhai_raw.json
python scrape_india_tolls.py --nhai-from-raw
```

## Toll & Route Cost Calculator Web App

Launch the interactive TollGuru-style route cost calculator locally (Python standard library + Leaflet.js + OSRM + Photon/Nominatim):

```bash
python app.py --port 8000
```

Then open `http://127.0.0.1:8000` in your browser. Features:
- Live Indian address autocomplete via Photon with Nominatim fallback
- Driving routes & alternatives via OSRM (`router.project-osrm.org`)
- Spatial polyline-to-plaza corridor matching (`toll_engine.py`) across all 1,708 valid-coordinate plazas
- All 8 vehicle classes (`2-Wheeler`, `Car/Jeep/Van`, `LCV`, `Bus/Truck`, `3-Axle`, `4–6 Axle`, `7+ Axle`, `HCM/EME`) & 4 trip types (`Single`, `Return 24h`, `Monthly`, `Commercial`)
- Fuel / EV consumption & cost estimation plus transparent warnings for `partial` state plazas and `closed_loop_zero` expressway gantries

