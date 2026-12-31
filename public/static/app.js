const map = L.map("map", { zoomControl: true }).setView([21.15, 79.09], 5);

L.tileLayer("https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}{r}.png", {
  attribution: "&copy; OpenStreetMap contributors &copy; CARTO",
  maxZoom: 19,
}).addTo(map);

const canvasRenderer = L.canvas({ padding: 0.5 });
const routeLayer = L.layerGroup().addTo(map);
const matchedPlazaLayer = L.layerGroup().addTo(map);
const allPlazasLayer = L.layerGroup();

let fuelDefaults = {
  petrol: { unit: "₹/L", default_price: 103.5, default_mileage: 16.0, mileage_unit: "km/L" },
  diesel: { unit: "₹/L", default_price: 90.0, default_mileage: 20.0, mileage_unit: "km/L" },
  cng: { unit: "₹/kg", default_price: 80.0, default_mileage: 24.0, mileage_unit: "km/kg" },
  ev: { unit: "₹/kWh", default_price: 10.0, default_mileage: 7.0, mileage_unit: "km/kWh" },
};

const selectedPoints = {
  origin: null,
  destination: null,
};

let lastResponse = null;
let selectedRouteIdx = 0;
let matchedMarkersByKey = {};

const originInput = document.getElementById("origin-input");
const destInput = document.getElementById("dest-input");
const originSuggestions = document.getElementById("origin-suggestions");
const destSuggestions = document.getElementById("dest-suggestions");
const vehicleSelect = document.getElementById("vehicle-select");
const tripSelect = document.getElementById("trip-select");
const fuelSelect = document.getElementById("fuel-select");
const mileageInput = document.getElementById("mileage-input");
const fuelPriceInput = document.getElementById("fuel-price-input");
const mileageLabel = document.getElementById("mileage-label");
const fuelPriceLabel = document.getElementById("fuel-price-label");
const bufferRange = document.getElementById("buffer-range");
const bufferValue = document.getElementById("buffer-value");
const calculateBtn = document.getElementById("calculate-btn");
const statusBanner = document.getElementById("status-banner");
const resultsSection = document.getElementById("results-section");
const routeCardsEl = document.getElementById("route-cards");
const auditWarningEl = document.getElementById("audit-warning");
const plazaListEl = document.getElementById("plaza-list");
const plazaCountChip = document.getElementById("plaza-count-chip");
const toggleAllPlazas = document.getElementById("toggle-all-plazas");

function showError(msg) {
  if (!msg) {
    statusBanner.classList.add("hidden");
    statusBanner.textContent = "";
    return;
  }
  statusBanner.textContent = msg;
  statusBanner.classList.remove("hidden");
}

function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text == null ? "" : String(text);
  return div.innerHTML;
}

async function initHealth() {
  try {
    const res = await fetch("/api/health");
    const data = await res.json();
    if (data.ok && data.dataset) {
      const ds = data.dataset;
      document.getElementById("dataset-badge").textContent =
        `${ds.indexed_plazas.toLocaleString()} indexed plazas (${ds.nhai_live} NHAI live + ${ds.state_netc} State/NETC)`;
      if (ds.fuel_defaults) {
        fuelDefaults = ds.fuel_defaults;
      }
    }
  } catch {
    document.getElementById("dataset-badge").textContent = "Dataset loaded locally";
  }
}

function setupAutocomplete(inputEl, listEl, role) {
  let timer = null;
  inputEl.addEventListener("input", () => {
    selectedPoints[role] = null;
    const q = inputEl.value.trim();
    clearTimeout(timer);
    if (q.length < 2) {
      listEl.classList.add("hidden");
      listEl.innerHTML = "";
      return;
    }
    timer = setTimeout(async () => {
      try {
        const res = await fetch(`/api/geocode?q=${encodeURIComponent(q)}&limit=6`);
        const data = await res.json();
        const items = data.results || [];
        if (!items.length) {
          listEl.classList.add("hidden");
          return;
        }
        listEl.innerHTML = items
          .map(
            (item, idx) =>
              `<div class="suggestion-item" data-idx="${idx}">${escapeHtml(item.label)}</div>`
          )
          .join("");
        listEl.classList.remove("hidden");
        listEl.querySelectorAll(".suggestion-item").forEach((el) => {
          el.addEventListener("click", () => {
            const picked = items[Number(el.dataset.idx)];
            inputEl.value = picked.label;
            selectedPoints[role] = picked;
            listEl.classList.add("hidden");
          });
        });
      } catch {
        listEl.classList.add("hidden");
      }
    }, 280);
  });

  document.addEventListener("click", (evt) => {
    if (!listEl.contains(evt.target) && evt.target !== inputEl) {
      listEl.classList.add("hidden");
    }
  });
}

setupAutocomplete(originInput, originSuggestions, "origin");
setupAutocomplete(destInput, destSuggestions, "destination");

fuelSelect.addEventListener("change", () => {
  const spec = fuelDefaults[fuelSelect.value] || fuelDefaults.petrol;
  mileageInput.value = spec.default_mileage;
  fuelPriceInput.value = spec.default_price;
  mileageLabel.textContent = `Mileage (${spec.mileage_unit})`;
  fuelPriceLabel.textContent = `Price (${spec.unit})`;
});

bufferRange.addEventListener("input", () => {
  bufferValue.textContent = `${bufferRange.value} m`;
});

document.getElementById("swap-btn").addEventListener("click", () => {
  const tmpVal = originInput.value;
  originInput.value = destInput.value;
  destInput.value = tmpVal;
  const tmpPt = selectedPoints.origin;
  selectedPoints.origin = selectedPoints.destination;
  selectedPoints.destination = tmpPt;
});

document.querySelectorAll(".preset-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    originInput.value = btn.dataset.origin;
    destInput.value = btn.dataset.dest;
    selectedPoints.origin = null;
    selectedPoints.destination = null;
    calculateRoute();
  });
});

let allPlazasLoaded = false;
toggleAllPlazas.addEventListener("change", async () => {
  if (toggleAllPlazas.checked) {
    if (!allPlazasLoaded) {
      const res = await fetch("/api/plazas?limit=2000");
      const data = await res.json();
      (data.plazas || []).forEach((p) => {
        const isNhai = p.data_source === "nhai_rajmargyatra_live";
        L.circleMarker([p.lat, p.lon], {
          renderer: canvasRenderer,
          radius: 4,
          color: isNhai ? "#1d4ed8" : "#d97706",
          fillColor: isNhai ? "#3b82f6" : "#fbbf24",
          fillOpacity: 0.7,
          weight: 1,
        })
          .bindPopup(
            `<strong>${escapeHtml(p.name)}</strong><br>` +
              `${escapeHtml(p.state || "")}${p.nh_no ? ` · NH-${escapeHtml(p.nh_no)}` : ""}<br>` +
              `Car Single: ${p.car_single != null ? `₹${p.car_single}` : "N/A"}`
          )
          .addTo(allPlazasLayer);
      });
      allPlazasLoaded = true;
    }
    allPlazasLayer.addTo(map);
  } else {
    map.removeLayer(allPlazasLayer);
  }
});

function formatRateLabel(plaza) {
  if (plaza.rate_status === "exempt_2w") return { text: "₹0 (Exempt)", cls: "rate-zero" };
  if (plaza.rate_status === "closed_loop_zero") return { text: "₹0 (Closed-Loop)", cls: "rate-zero" };
  if (plaza.rate == null) return { text: "Rate N/A", cls: "rate-missing" };
  return { text: `₹${plaza.rate}`, cls: "rate-priced" };
}

function renderSelectedRoute() {
  if (!lastResponse || !lastResponse.routes.length) return;

  routeLayer.clearLayers();
  matchedPlazaLayer.clearLayers();
  matchedMarkersByKey = {};

  const routes = lastResponse.routes;
  const activeRoute = routes[selectedRouteIdx] || routes[0];

  // Draw inactive routes first so the active polyline sits on top
  routes.forEach((rt, idx) => {
    if (idx === selectedRouteIdx) return;
    const latlngs = (rt.geometry?.coordinates || []).map(([lon, lat]) => [lat, lon]);
    const poly = L.polyline(latlngs, {
      color: "#94a3b8",
      weight: 5,
      opacity: 0.65,
      dashArray: "6,6",
    }).addTo(routeLayer);
    poly.on("click", () => {
      selectedRouteIdx = idx;
      renderSelectedRoute();
    });
  });

  const activeLatLngs = (activeRoute.geometry?.coordinates || []).map(([lon, lat]) => [lat, lon]);
  const activePoly = L.polyline(activeLatLngs, {
    color: "#2563eb",
    weight: 6,
    opacity: 0.9,
  }).addTo(routeLayer);

  const { origin, destination } = lastResponse;
  L.circleMarker([origin.lat, origin.lon], {
    radius: 8,
    color: "#14532d",
    fillColor: "#16a34a",
    fillOpacity: 1,
    weight: 2,
  })
    .bindPopup(`<strong>Origin</strong><br>${escapeHtml(origin.label)}`)
    .addTo(routeLayer);

  L.circleMarker([destination.lat, destination.lon], {
    radius: 8,
    color: "#7f1d1d",
    fillColor: "#dc2626",
    fillOpacity: 1,
    weight: 2,
  })
    .bindPopup(`<strong>Destination</strong><br>${escapeHtml(destination.label)}`)
    .addTo(routeLayer);

  // Add toll plaza markers along the active route
  activeRoute.toll_plazas.forEach((p, idx) => {
    const rateInfo = formatRateLabel(p);
    let fill = "#2563eb";
    let stroke = "#1e3a8a";
    if (p.rate_status === "missing") {
      fill = "#f59e0b";
      stroke = "#92400e";
    } else if (p.rate_status === "exempt_2w" || p.rate_status === "closed_loop_zero" || p.rate_status === "zero") {
      fill = "#64748b";
      stroke = "#334155";
    }

    const marker = L.circleMarker([p.lat, p.lon], {
      radius: 7,
      color: stroke,
      fillColor: fill,
      fillOpacity: 0.95,
      weight: 2,
    })
      .bindPopup(
        `<div style="min-width:200px">` +
          `<strong>#${idx + 1} ${escapeHtml(p.name)}</strong><br>` +
          `<span style="color:#475569">${escapeHtml(p.state || "")}${p.nh_no ? ` · NH-${escapeHtml(p.nh_no)}` : ""}</span><br>` +
          `<strong>Toll:</strong> ${escapeHtml(rateInfo.text)}<br>` +
          `<strong>Route km:</strong> ${p.route_km} km (${p.offset_m} m from road)<br>` +
          `<strong>Source:</strong> ${escapeHtml(p.data_confidence || p.data_source)}` +
          (p.concessions ? `<br><small style="color:#475569">${escapeHtml(p.concessions)}</small>` : "") +
          `</div>`
      )
      .addTo(matchedPlazaLayer);

    matchedMarkersByKey[`${idx}`] = marker;
  });

  if (activeLatLngs.length > 1) {
    map.fitBounds(activePoly.getBounds(), { padding: [36, 36] });
  }

  // Render route cards
  routeCardsEl.innerHTML = routes
    .map((rt, idx) => {
      const badgesHtml = (rt.badges || [])
        .map((b) => {
          const cls =
            b === "Fastest" ? "badge-fastest" : b === "Cheapest" ? "badge-cheapest" : "badge-partial";
          return `<span class="badge ${cls}">${escapeHtml(b)}</span>`;
        })
        .join("");
      return (
        `<div class="route-card ${idx === selectedRouteIdx ? "active" : ""}" data-idx="${idx}">` +
        `<div class="route-card-top">` +
        `<div class="route-title-wrap">${escapeHtml(rt.name)} ${badgesHtml}</div>` +
        `<div class="route-total">₹${rt.total_cost_inr.toLocaleString()}</div>` +
        `</div>` +
        `<div class="route-metrics">` +
        `<span><strong>${rt.trip_distance_km} km</strong> · ${escapeHtml(rt.duration_text)}</span>` +
        `<span>Toll: <strong>₹${rt.toll_summary.total_toll_inr}</strong> (${rt.toll_summary.matched_count} plazas)</span>` +
        `<span>Fuel: <strong>₹${rt.fuel_summary.fuel_cost_inr}</strong> (${rt.fuel_summary.units_consumed} units)</span>` +
        `</div>` +
        `</div>`
      );
    })
    .join("");

  routeCardsEl.querySelectorAll(".route-card").forEach((card) => {
    card.addEventListener("click", () => {
      selectedRouteIdx = Number(card.dataset.idx);
      renderSelectedRoute();
    });
  });

  // Audit warnings for missing state highway rates or closed-loop expressways
  const warnParts = [];
  if (activeRoute.toll_summary.missing_rate_count > 0) {
    warnParts.push(
      `${activeRoute.toll_summary.missing_rate_count} matched state/NETC plaza(s) have missing rate data in the dataset and are excluded from the toll sum.`
    );
  }
  if (activeRoute.toll_summary.closed_loop_zero_count > 0) {
    warnParts.push(
      `${activeRoute.toll_summary.closed_loop_zero_count} plaza(s) are closed-loop expressway entry/exit gantries (₹0 per-gantry in NHAI feed; actual toll depends on exit distance).`
    );
  }
  if (warnParts.length) {
    auditWarningEl.textContent = warnParts.join(" ");
    auditWarningEl.classList.remove("hidden");
  } else {
    auditWarningEl.classList.add("hidden");
  }

  plazaCountChip.textContent = `${activeRoute.toll_plazas.length} plazas`;

  if (!activeRoute.toll_plazas.length) {
    plazaListEl.innerHTML = `<div class="plaza-item"><div class="plaza-meta">No toll plazas matched within ${lastResponse.buffer_m} m of this route.</div></div>`;
  } else {
    plazaListEl.innerHTML = activeRoute.toll_plazas
      .map((p, idx) => {
        const rateInfo = formatRateLabel(p);
        return (
          `<div class="plaza-item" data-idx="${idx}">` +
          `<div class="plaza-top">` +
          `<div class="plaza-name">${idx + 1}. ${escapeHtml(p.name)}</div>` +
          `<div class="plaza-rate ${rateInfo.cls}">${escapeHtml(rateInfo.text)}</div>` +
          `</div>` +
          `<div class="plaza-meta">` +
          `<span>${p.route_km} km</span>` +
          `<span>${escapeHtml(p.state || "Unknown State")}</span>` +
          (p.nh_no ? `<span>NH-${escapeHtml(p.nh_no)}</span>` : "") +
          `<span>${escapeHtml(p.data_confidence || p.data_source)}</span>` +
          `</div>` +
          `</div>`
        );
      })
      .join("");

    plazaListEl.querySelectorAll(".plaza-item").forEach((el) => {
      el.addEventListener("click", () => {
        const marker = matchedMarkersByKey[el.dataset.idx];
        if (marker) {
          map.setView(marker.getLatLng(), Math.max(map.getZoom(), 11));
          marker.openPopup();
        }
      });
    });
  }

  resultsSection.classList.remove("hidden");
}

async function calculateRoute() {
  const originVal = selectedPoints.origin || originInput.value.trim();
  const destVal = selectedPoints.destination || destInput.value.trim();
  if (!originVal || !destVal) {
    showError("Please enter both an origin and a destination.");
    return;
  }

  showError("");
  calculateBtn.disabled = true;
  calculateBtn.textContent = "Routing & Matching Plazas…";

  try {
    const res = await fetch("/api/route-cost", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        origin: originVal,
        destination: destVal,
        vehicle_class: vehicleSelect.value,
        trip_type: tripSelect.value,
        fuel_type: fuelSelect.value,
        mileage: Number(mileageInput.value),
        fuel_price: Number(fuelPriceInput.value),
        buffer_m: Number(bufferRange.value),
      }),
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.error || `Request failed (${res.status})`);
    }
    lastResponse = data;
    selectedRouteIdx = 0;
    originInput.value = data.origin.label;
    destInput.value = data.destination.label;
    selectedPoints.origin = data.origin;
    selectedPoints.destination = data.destination;
    renderSelectedRoute();
  } catch (err) {
    showError(err.message || "Failed to compute route cost.");
  } finally {
    calculateBtn.disabled = false;
    calculateBtn.textContent = "Calculate Toll & Fuel Cost";
  }
}

document.getElementById("route-form").addEventListener("submit", (evt) => {
  evt.preventDefault();
  calculateRoute();
});

initHealth();
