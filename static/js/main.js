/* ════════════════════════════════════════════════════════════
   SmartPlanner — main.js
   ════════════════════════════════════════════════════════════ */

// ── Map init ──────────────────────────────────────────────────
// Region (kept in sync with region_config.py through /api/region)
const REGION = {
    name: 'South Mumbai (CSMT - Marine Drive)', center: [18.9420, 72.8290], zoom: 14,
    case_study: { title: 'IEEE case study: CSMT to Marine Drive',
        start: { name: 'CSMT (Chhatrapati Shivaji Maharaj Terminus)', lat: 18.9400, lng: 72.8355 },
        end: { name: 'Marine Drive (near Marine Lines)', lat: 18.9440, lng: 72.8228 } }
};
const map = L.map('map', { zoomControl: false }).setView(REGION.center, REGION.zoom);
let markerLayer = L.layerGroup().addTo(map);
let routeLayer = L.layerGroup().addTo(map);

L.control.zoom({ position: 'bottomright' }).addTo(map);

L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
    attribution: '© OpenStreetMap contributors'
}).addTo(map);

map.whenReady(() => setTimeout(() => map.invalidateSize(), 100));
map.getContainer().style.pointerEvents = 'auto';

// ── State ─────────────────────────────────────────────────────
let currentStart = null;
let currentEnd = null;
let startMarker = null;
let endMarker = null;
let routeLayers = { fastest: null, comfortable: null, accessible: null };

// ── Snap route ends to the markers the user placed ───────────────
// The routed path starts/ends at the nearest graph NODE, which can lie beyond the marker.
// Trim that overshoot and draw a dashed link from the marker to the road.
const connectorLayer = L.layerGroup().addTo(map);

function _nearestOnPolyline(pts, p, from, to) {
    const kx = Math.cos(p.lat * Math.PI / 180) * 111320, ky = 110540;      // metres per degree (local planar approximation)
    let best = null;
    for (let i = from; i < Math.min(to, pts.length - 1); i++) {
        const ax = (pts[i][1] - p.lng) * kx, ay = (pts[i][0] - p.lat) * ky;
        const bx = (pts[i + 1][1] - p.lng) * kx, by = (pts[i + 1][0] - p.lat) * ky;
        const dx = bx - ax, dy = by - ay, len2 = dx * dx + dy * dy;
        const t = len2 === 0 ? 0 : Math.max(0, Math.min(1, -(ax * dx + ay * dy) / len2));
        const d = Math.hypot(ax + t * dx, ay + t * dy);
        if (!best || d < best.dist) {
            best = { i, dist: d, point: [pts[i][0] + t * (pts[i + 1][0] - pts[i][0]), pts[i][1] + t * (pts[i + 1][1] - pts[i][1])] };
        }
    }
    return best;
}

function trimRouteToMarkers(route, startLL, endLL) {
    let pts = route.map(q => [q[0], q[1]]);
    if (pts.length < 2 || !startLL || !endLL) return { coords: pts, links: [] };
    const half = Math.max(1, Math.ceil((pts.length - 1) / 2));
    const s = _nearestOnPolyline(pts, startLL, 0, half);                    // start lies in the first half of the route
    pts = [s.point, ...pts.slice(s.i + 1)];
    if (pts.length < 2) pts = [s.point, s.point];
    const e = _nearestOnPolyline(pts, endLL, Math.floor((pts.length - 1) / 2), pts.length - 1);   // end in the second half
    pts = [...pts.slice(0, e.i + 1), e.point];
    const links = [];
    if (s.dist > 2) links.push([[startLL.lat, startLL.lng], s.point]);
    if (e.dist > 2) links.push([[endLL.lat, endLL.lng], e.point]);
    return { coords: pts, links };
}
let routeDataByType = {};
let visibleRoutes = new Set(['fastest', 'comfortable', 'accessible']);
let activeRouteType = 'fastest';
let latestRouteStats = [];

// ── Distinct markers: A = start, B = end, diamond with warning sign = reported obstacle ──
const pinStyle = 'display:flex;align-items:center;justify-content:center;color:#fff;font:700 14px/1 sans-serif;border:3px solid #fff;box-shadow:0 2px 6px rgba(0,0,0,.45);';
const START_ICON = L.divIcon({
    className: '', iconSize: [30, 30], iconAnchor: [15, 15], popupAnchor: [0, -15],
    html: `<div style="${pinStyle}width:30px;height:30px;border-radius:50%;background:#16a34a">A</div>`
});
const END_ICON = L.divIcon({
    className: '', iconSize: [30, 30], iconAnchor: [15, 15], popupAnchor: [0, -15],
    html: `<div style="${pinStyle}width:30px;height:30px;border-radius:50%;background:#dc2626">B</div>`
});
const OBSTACLE_ICON = L.divIcon({
    className: '', iconSize: [28, 28], iconAnchor: [14, 14], popupAnchor: [0, -14],
    html: `<div style="${pinStyle}width:28px;height:28px;border-radius:6px;background:#f59e0b;transform:rotate(45deg)"><span style="transform:rotate(-45deg)">⚠</span></div>`
});

const obstacleLayer = L.layerGroup().addTo(map);
function addObstacleMarker(lat, lng, description, id, type) {
    const text = description ? ': ' + String(description).replace(/[<>&]/g, '') : '';
    const kind = type && type !== 'other' ? ' (' + String(type).replace(/[<>&_]/g, ' ') + ')' : '';
    const btn = id ? `<br><button onclick="resolveObstacle(${Number(id)})" style="margin-top:6px;padding:3px 8px;cursor:pointer">✓ Mark resolved</button>` : '';
    L.marker([lat, lng], { icon: OBSTACLE_ICON, zIndexOffset: -100 }).addTo(obstacleLayer)
        .bindPopup('⚠ Reported obstacle' + kind + text + btn);
}
async function resolveObstacle(id) {
    try {
        const res = await fetch('/resolve_obstacle/' + id, { method: 'POST' });
        if (res.status === 401 || res.redirected) { alert('Please log in to mark an obstacle as resolved.'); return; }
        const data = await res.json();
        if (data.success) { map.closePopup(); await loadObstacles(); } else { alert(data.error || 'Could not resolve.'); }
    } catch (e) { alert('Could not resolve obstacle.'); }
}
async function loadObstacles() {
    try {
        const res = await fetch('/api/obstacles');
        if (!res.ok) return;
        obstacleLayer.clearLayers();
        (await res.json()).forEach(o => addObstacleMarker(o.lat, o.lng, o.description, o.id, o.obstacle_type));
    } catch (e) { console.warn('Could not load obstacles', e); }
}

function riskPill(r) {
    const c = { Low: '#16a34a', Moderate: '#d97706', High: '#dc2626' }[r.level] || '#64748b';
    const pct = Math.round((r.avg_probability || 0) * 100);
    return `<div style="margin-top:6px"><span style="display:inline-block;padding:2px 8px;border-radius:999px;background:${c};color:#fff;font-size:11px;font-weight:700">🎲 Obstacle risk: ${r.level} · ${pct}%</span></div>`;
}

const mapLegend = L.control({ position: 'bottomleft' });
mapLegend.onAdd = () => {
    const d = L.DomUtil.create('div');
    d.style.cssText = 'background:rgba(15,23,42,.88);color:#e5e7eb;padding:8px 10px;border-radius:8px;font:12px/1.6 sans-serif';
    d.innerHTML = '<b style="color:#22c55e">A</b> Start &nbsp; <b style="color:#ef4444">B</b> End &nbsp; <b style="color:#f59e0b">⚠</b> Reported obstacle';
    return d;
};
mapLegend.addTo(map);
loadObstacles();

// ── Info control ──────────────────────────────────────────────
const info = L.control({ position: 'bottomleft' });
info.onAdd = function () {
    this._div = L.DomUtil.create('div', 'info');
    this.update();
    return this._div;
};
info.update = function (text = 'Click map or search to set start point.') {
    this._div.innerHTML = text;
};
info.addTo(map);

// ── Helpers ───────────────────────────────────────────────────
function formatDistanceMeters(m) { return `${(m / 1000).toFixed(2)} km`; }
function formatMinutes(min) { return `${Math.round(min)} min`; }

function updateHint() {
    const t = document.getElementById('hint-target');
    if (!t) return;
    if (!startMarker) t.textContent = 'start';
    else if (!endMarker) t.textContent = 'end';
    else t.textContent = 'start (reset)';
}

// ── Markers ───────────────────────────────────────────────────
function setStartPoint(latlng, label = 'Start') {
    if (startMarker) markerLayer.removeLayer(startMarker);
    startMarker = L.marker([latlng.lat, latlng.lng], { draggable: true, icon: START_ICON })
        .addTo(markerLayer).bindPopup(label);
    startMarker.on('dragend', () => {
        const p = startMarker.getLatLng();
        currentStart = { lat: p.lat, lng: p.lng };
    });
    currentStart = { lat: latlng.lat, lng: latlng.lng };
    info.update('Start set. Now select destination.');
    updateHint();
    markCardFilled('start-card', !!label && label !== 'Start');
}

function setEndPoint(latlng, label = 'End') {
    if (endMarker) markerLayer.removeLayer(endMarker);
    endMarker = L.marker([latlng.lat, latlng.lng], { draggable: true, icon: END_ICON })
        .addTo(markerLayer).bindPopup(label);
    endMarker.on('dragend', () => {
        const p = endMarker.getLatLng();
        currentEnd = { lat: p.lat, lng: p.lng };
    });
    currentEnd = { lat: latlng.lat, lng: latlng.lng };
    info.update('Both points set. Click "Calculate Routes".');
    updateHint();
    markCardFilled('end-card', !!label && label !== 'End');
}

function markCardFilled(cardId, filled) {
    const card = document.getElementById(cardId);
    if (card) card.classList.toggle('has-value', filled);
}

// ── Search ────────────────────────────────────────────────────
async function searchPlaces(query) {
    if (!query || query.trim().length < 3) return [];
    const url = `https://nominatim.openstreetmap.org/search?format=jsonv2&q=${encodeURIComponent(query)}&limit=6`;
    try {
        const res = await fetch(url, { headers: { Accept: 'application/json' } });
        if (!res.ok) return [];
        return await res.json();
    } catch { return []; }
}

function renderSuggestions(containerId, results, kind) {
    const container = document.getElementById(containerId);
    if (!container) return;

    if (!results.length) {
        container.classList.remove('open');
        container.innerHTML = '';
        return;
    }

    container.innerHTML = results.map(place => `
    <div class="suggestion-item"
      data-kind="${kind}"
      data-lat="${place.lat}"
      data-lon="${place.lon}"
      data-name="${place.display_name}">
      ${place.display_name}
    </div>
  `).join('');
    container.classList.add('open');

    container.querySelectorAll('.suggestion-item').forEach(item => {
        item.addEventListener('click', () => {
            const latlng = { lat: parseFloat(item.dataset.lat), lng: parseFloat(item.dataset.lon) };
            const name = item.dataset.name;
            if (kind === 'start') {
                setStartPoint(latlng, `Start: ${name}`);
                const inp = document.getElementById('start-search');
                if (inp) { inp.value = name; inp.closest('.search-card')?.classList.add('has-value'); }
                container.classList.remove('open');
            } else {
                setEndPoint(latlng, `End: ${name}`);
                const inp = document.getElementById('end-search');
                if (inp) { inp.value = name; inp.closest('.search-card')?.classList.add('has-value'); }
                container.classList.remove('open');
            }
            map.setView([latlng.lat, latlng.lng], 16);
        });
    });
}

function setupSearchBox(inputId, buttonId, suggestionsId, kind) {
    const input = document.getElementById(inputId);
    const suggestions = document.getElementById(suggestionsId);
    let debounce = null;

    input?.addEventListener('input', () => {
        clearTimeout(debounce);
        input.closest('.search-card')?.classList.toggle('has-value', input.value.length > 0);
        debounce = setTimeout(async () => {
            const q = input.value.trim();
            if (q.length < 3) { suggestions.classList.remove('open'); suggestions.innerHTML = ''; return; }
            renderSuggestions(suggestionsId, await searchPlaces(q), kind);
        }, 300);
    });

    // Button id may be null in new HTML (no explicit set-btn), so guard
    const button = buttonId ? document.getElementById(buttonId) : null;
    button?.addEventListener('click', async () => {
        const q = input.value.trim();
        const results = await searchPlaces(q);
        if (!results.length) { alert('No location found.'); return; }
        const first = results[0];
        const latlng = { lat: parseFloat(first.lat), lng: parseFloat(first.lon) };
        kind === 'start' ? setStartPoint(latlng, `Start: ${first.display_name}`)
            : setEndPoint(latlng, `End: ${first.display_name}`);
        map.setView([latlng.lat, latlng.lng], 16);
        suggestions.classList.remove('open');
    });

    input?.addEventListener('focus', () => {
        if (suggestions.children.length > 0) suggestions.classList.add('open');
    });

    document.addEventListener('click', (e) => {
        if (!input?.contains(e.target) && !suggestions.contains(e.target)) {
            suggestions.classList.remove('open');
        }
    });
}

// ── Clear buttons ─────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', () => {
    document.getElementById('clear-start')?.addEventListener('click', () => {
        const inp = document.getElementById('start-search');
        if (inp) { inp.value = ''; }
        document.getElementById('start-card')?.classList.remove('has-value');
        document.getElementById('start-suggestions')?.classList.remove('open');
        if (startMarker) { markerLayer.removeLayer(startMarker); startMarker = null; }
        currentStart = null;
        updateHint();
        info.update('Start cleared. Click map or search to set start.');
    });

    document.getElementById('clear-end')?.addEventListener('click', () => {
        const inp = document.getElementById('end-search');
        if (inp) { inp.value = ''; }
        document.getElementById('end-card')?.classList.remove('has-value');
        document.getElementById('end-suggestions')?.classList.remove('open');
        if (endMarker) { markerLayer.removeLayer(endMarker); endMarker = null; }
        currentEnd = null;
        updateHint();
        info.update('Destination cleared.');
    });

    // Swap button
    document.getElementById('swap-btn')?.addEventListener('click', () => {
        const si = document.getElementById('start-search');
        const ei = document.getElementById('end-search');
        const sv = si?.value || '';
        const ev = ei?.value || '';
        if (si) si.value = ev;
        if (ei) ei.value = sv;

        const tmpPt = currentStart;
        currentStart = currentEnd;
        currentEnd = tmpPt;

        if (currentStart && startMarker) {
            startMarker.setLatLng([currentStart.lat, currentStart.lng]);
        }
        if (currentEnd && endMarker) {
            endMarker.setLatLng([currentEnd.lat, currentEnd.lng]);
        }
        updateHint();
    });

    // Sidebar toggle
    document.getElementById('sidebar-toggle')?.addEventListener('click', () => {
        document.getElementById('sidebar')?.classList.toggle('collapsed');
        setTimeout(() => map.invalidateSize(), 320);
    });

    setupSearchBox('start-search', null, 'start-suggestions', 'start');
    setupSearchBox('end-search', null, 'end-suggestions', 'end');
    updateHint();
});

// ── Preference sliders ─────────────────────────────────────────
const slopeSlider = document.getElementById('slope');
const comfortSlider = document.getElementById('comfort');
const slopeValue = document.getElementById('slopeValue');
const comfortValue = document.getElementById('comfortValue');

slopeSlider?.addEventListener('input', () => { if (slopeValue) slopeValue.textContent = slopeSlider.value; });
comfortSlider?.addEventListener('input', () => { if (comfortValue) comfortValue.textContent = comfortSlider.value; });

// ── Button wiring ─────────────────────────────────────────────
document.getElementById('calculate-routes')?.addEventListener('click', calculateAllRoutes);
document.getElementById('clear-routes-btn')?.addEventListener('click', clearRoutesOnly);
document.getElementById('new-trip-btn')?.addEventListener('click', newTrip);
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') clearRoutesOnly(); });
document.getElementById('save-profile')?.addEventListener('click', saveCurrentProfile);
document.getElementById('show-fastest')?.addEventListener('click', () => toggleRouteVisibility('fastest'));
document.getElementById('show-comfortable')?.addEventListener('click', () => toggleRouteVisibility('comfortable'));
document.getElementById('show-accessible')?.addEventListener('click', () => toggleRouteVisibility('accessible'));
document.getElementById('show-all')?.addEventListener('click', showAllRoutes);
document.getElementById('zoom-all-btn')?.addEventListener('click', zoomAllRoutes);
document.getElementById('focus-fastest-btn')?.addEventListener('click', () => focusRoute('fastest'));
document.getElementById('focus-comfortable-btn')?.addEventListener('click', () => focusRoute('comfortable'));
document.getElementById('focus-accessible-btn')?.addEventListener('click', () => focusRoute('accessible'));

// ── Load user profile on page load ───────────────────────────
document.addEventListener('DOMContentLoaded', async () => {
    try {
        const res = await fetch('/api/me');
        if (!res.ok) return;
        const me = await res.json();
        if (slopeSlider) { slopeSlider.value = me.max_slope; if (slopeValue) slopeValue.textContent = me.max_slope; }
        if (comfortSlider) { comfortSlider.value = me.comfort_weight; if (comfortValue) comfortValue.textContent = me.comfort_weight; }
        const gravel = document.getElementById('gravel');
        if (gravel) gravel.checked = me.disliked_surfaces.includes('gravel');
        const userNameEl = document.getElementById('user-name');
        if (userNameEl) userNameEl.textContent = me.name;
    } catch { /* silent */ }

    if (typeof loadProfiles === 'function') loadProfiles();
});

// ── Map click ─────────────────────────────────────────────────
map.on('click', function (e) {
    if (!startMarker) setStartPoint(e.latlng, 'Start');
    else if (!endMarker) setEndPoint(e.latlng, 'End');
    else { clearSelectionOnly(); setStartPoint(e.latlng, 'Start'); }
});

// ── Right-click obstacle report ───────────────────────────────
map.on('contextmenu', async function (e) {
    const description = prompt('Describe the obstacle:');
    if (!description) return;
    try {
        const response = await fetch('/report_obstacle', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ lat: e.latlng.lat, lng: e.latlng.lng, description })
        });
        const result = await response.json();
        if (result.success) {
            alert('Obstacle reported successfully.');
            loadObstacles();
        } else {
            alert(result.error || 'Failed to report obstacle.');
        }
    } catch (err) { alert('Failed to report obstacle.'); }
});

// ── Route calculation ─────────────────────────────────────────
function setActiveRouteCard(routeType) {
    document.querySelectorAll('.route-card-btn').forEach(btn =>
        btn.classList.toggle('active', btn.dataset.route === routeType));
}

function clearSelectionOnly() {
    if (startMarker) { map.removeLayer(startMarker); startMarker = null; }
    if (endMarker) { map.removeLayer(endMarker); endMarker = null; }
}

function clearAllRoutes() {
    connectorLayer.clearLayers();
    Object.values(routeLayers).forEach(layer => {
        if (layer && map.hasLayer(layer)) map.removeLayer(layer);
    });
    routeLayers = { fastest: null, comfortable: null, accessible: null };
    routeDataByType = {};
    visibleRoutes = new Set(['fastest', 'comfortable', 'accessible']);
    const rcp = document.getElementById('route-details-panel');
    if (rcp) rcp.style.display = 'none';
}

function clearRoutesOnly() {
    clearAllRoutes();
    latestRouteStats = [];
    const stats = document.getElementById('route-stats'); if (stats) stats.innerHTML = '';
    const seg = document.getElementById('segment-list'); if (seg) seg.innerHTML = '';
    info.update('Routes cleared. A and B kept: change profile and calculate again.');
}

function newTrip() {
    clearRoutesOnly();
    document.getElementById('clear-start')?.click();
    document.getElementById('clear-end')?.click();
    map.setView(REGION.center, REGION.zoom);
    info.update('New trip. Click the map or search to set start (A).');
}

async function calculateAllRoutes() {
    if (!startMarker || !endMarker) {
        alert('Please select both start and end points first.');
        return;
    }

    const startPoint = currentStart || startMarker?.getLatLng();
    const endPoint = currentEnd || endMarker?.getLatLng();

    const dislikedSurfaces = [];
    if (document.getElementById('gravel')?.checked) dislikedSurfaces.push('gravel');

    const userProfile = {
        max_slope: parseFloat(document.getElementById('slope')?.value || 4),
        disliked_surfaces: dislikedSurfaces,
        comfort_weight: parseFloat(document.getElementById('comfort')?.value || 0.5)
    };

    const routeTypes = ['fastest', 'comfortable', 'accessible'];
    const routeColors = { fastest: '#ef4444', comfortable: '#22c55e', accessible: '#3b82f6' };
    const routeNames = { fastest: 'Fastest', comfortable: 'Most Comfortable', accessible: 'Most Accessible' };
    const routeStats = [];

    clearAllRoutes();

    const btn = document.getElementById('calculate-routes');
    if (btn) { btn.disabled = true; btn.textContent = 'Calculating…'; }

    for (const routeType of routeTypes) {
        try {
            const response = await fetch('/get_route', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    start: { lat: startPoint.lat, lng: startPoint.lng },
                    end: { lat: endPoint.lat, lng: endPoint.lng },
                    profile: userProfile,
                    route_type: routeType
                })
            });
            const data = await response.json();
            if (!response.ok || !data.route || data.route.length < 2) continue;

            const fit = trimRouteToMarkers(data.route, startMarker && startMarker.getLatLng(), endMarker && endMarker.getLatLng());
            const polyline = L.polyline(fit.coords, {
                color: routeColors[routeType], weight: 5, opacity: 0.9
            }).addTo(map);
            fit.links.forEach(l => L.polyline(l, { color: '#94a3b8', weight: 3, dashArray: '4 6', opacity: 0.9, interactive: false }).addTo(connectorLayer));

            polyline.on('click', () => {
                activeRouteType = routeType;
                setActiveRouteCard(routeType);
                showRouteDetails(routeType);
                focusRoute(routeType);
            });

            routeLayers[routeType] = polyline;
            routeDataByType[routeType] = data;

            routeStats.push({
                type: routeType, name: routeNames[routeType],
                color: routeColors[routeType],
                stats: data.stats, risk: data.risk, segments: data.segments || [], bounds: data.bounds
            });
        } catch (err) { console.error(`Route error (${routeType}):`, err); }
    }

    if (btn) { btn.disabled = false; btn.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><polygon points="5 3 19 12 5 21 5 3"/></svg> Calculate Routes'; }

    displayRouteComparison(routeStats);
    activeRouteType = routeStats[0]?.type || 'fastest';
    setActiveRouteCard(activeRouteType);
    showRouteDetails(activeRouteType);
    zoomAllRoutes();
    info.update('Routes calculated. Click a route to inspect it.');
}

function displayRouteComparison(routeStats) {
    latestRouteStats = routeStats;
    const statsDiv = document.getElementById('route-stats');
    const panel = document.getElementById('route-details-panel');

    if (!routeStats.length) {
        if (statsDiv) statsDiv.innerHTML = '<div style="color:var(--text-2);font-size:13px">No routes found.</div>';
        return;
    }

    if (statsDiv) statsDiv.innerHTML = `
    <div class="route-grid">
      ${routeStats.map(route => {
        const s = route.stats;
        return `<button class="route-card-btn" data-route="${route.type}">
          <h3 style="color:${route.color}">${route.name}</h3>
          <div>📏 ${formatDistanceMeters(s.length)}</div>
          <div>⏱ ${formatMinutes(s.estimated_time)}</div>
          <div>📈 Avg slope ${s.avg_slope.toFixed(1)}%</div>
          <div>⭐ Accessibility ${s.accessibility_score}/100</div>
          ${route.risk ? riskPill(route.risk) : '<div style="opacity:.6;margin-top:6px">🎲 Risk: no data</div>'}
        </button>`;
    }).join('')}
    </div>`;

    if (panel) panel.style.display = '';

    statsDiv?.querySelectorAll('.route-card-btn').forEach(btn => {
        btn.addEventListener('click', () => {
            activeRouteType = btn.dataset.route;
            setActiveRouteCard(activeRouteType);
            showRouteDetails(activeRouteType);
            focusRoute(activeRouteType);
        });
    });

    setActiveRouteCard(routeStats[0].type);
    showRouteDetails(routeStats[0].type);
}

function showRouteDetails(routeType) {
    const segmentList = document.getElementById('segment-list');
    const route = latestRouteStats.find(r => r.type === routeType);
    if (!route || !segmentList) return;

    const s = route.stats;
    const segments = route.segments || [];

    segmentList.innerHTML = `
    <h2 style="margin-top:14px">${route.name} — Segments</h2>
    <div class="details-grid">
      <div>♿ Accessibility<br><strong>${s.accessibility_score}/100</strong></div>
      <div>📈 Avg slope<br><strong>${s.avg_slope.toFixed(1)}%</strong></div>
      <div>⛰ Max slope<br><strong>${s.max_slope.toFixed(1)}%</strong></div>
      <div>⚠️ Obstacles<br><strong>${s.obstacle_count}</strong></div>
    </div>
    <div style="margin-top:8px">
      ${segments.slice(0, 10).map(seg => `
        <div class="segment-row">
          <b>#${seg.index} · ${seg.highway_type}</b><br>
          ${seg.length.toFixed(1)} m · ${seg.slope_known === false ? 'slope n/a' : seg.slope.toFixed(1) + '% slope'} · ${seg.surface}
        </div>`).join('')}
    </div>`;
}

// ── Route visibility ──────────────────────────────────────────
function zoomAllRoutes() {
    const layers = Object.values(routeLayers).filter(Boolean);
    if (!layers.length) return;
    map.fitBounds(L.featureGroup(layers).getBounds(), { padding: [40, 40], maxZoom: 18, animate: true });
}

function focusRoute(routeType) {
    const layer = routeLayers[routeType];
    if (!layer) return;
    Object.entries(routeLayers).forEach(([type, line]) => {
        if (!line) return;
        line.setStyle({ opacity: type === routeType ? 1 : 0.2, weight: type === routeType ? 7 : 4 });
    });
    map.fitBounds(layer.getBounds(), { padding: [40, 40], maxZoom: 19, animate: true });
}

function toggleRouteVisibility(routeType) {
    visibleRoutes.has(routeType) ? visibleRoutes.delete(routeType) : visibleRoutes.add(routeType);
    updateRouteVisibility();
}

function showAllRoutes() {
    visibleRoutes = new Set(['fastest', 'comfortable', 'accessible']);
    updateRouteVisibility();
    zoomAllRoutes();
}

function updateRouteVisibility() {
    Object.keys(routeLayers).forEach(routeType => {
        const layer = routeLayers[routeType];
        if (!layer) return;
        visibleRoutes.has(routeType) ? (!map.hasLayer(layer) && layer.addTo(map))
            : (map.hasLayer(layer) && map.removeLayer(layer));
    });
    document.querySelectorAll('.route-btn').forEach(btn => {
        const rt = btn.dataset.route;
        if (!rt || rt === 'all') return;
        btn.classList.toggle('active', visibleRoutes.has(rt));
    });
}

// ── Profile management ────────────────────────────────────────
async function saveCurrentProfile() {
    const profileName = prompt('Enter a name for this profile:');
    if (!profileName?.trim()) return;

    const dislikedSurfaces = [];
    if (document.getElementById('gravel')?.checked) dislikedSurfaces.push('gravel');

    try {
        const response = await fetch('/create_profile', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                profile_name: profileName.trim(),
                max_slope: parseFloat(document.getElementById('slope')?.value || 4),
                disliked_surfaces: dislikedSurfaces,
                comfort_weight: parseFloat(document.getElementById('comfort')?.value || 0.5)
            })
        });
        const result = await response.json();
        if (result.success) { alert('Profile saved!'); if (typeof loadProfiles === 'function') loadProfiles(); }
        else alert('Error: ' + result.error);
    } catch { alert('Failed to save profile.'); }
}

async function handleRouteCalculation() { /* auto-recalculate hook */ }

// ── IEEE case study button + region sync ──────────────────────
function loadIeeeCaseStudy() {
    const cs = REGION.case_study;
    if (!cs) return;
    clearRoutesOnly();
    setStartPoint({ lat: cs.start.lat, lng: cs.start.lng }, 'Start: ' + cs.start.name);
    setEndPoint({ lat: cs.end.lat, lng: cs.end.lng }, 'End: ' + cs.end.name);
    const s = document.getElementById('start-search'), e = document.getElementById('end-search');
    if (s) { s.value = cs.start.name; s.closest('.search-card')?.classList.add('has-value'); }
    if (e) { e.value = cs.end.name; e.closest('.search-card')?.classList.add('has-value'); }
    map.fitBounds([[cs.start.lat, cs.start.lng], [cs.end.lat, cs.end.lng]], { padding: [80, 80], maxZoom: 16 });
    info.update(cs.title + ': calculating routes...');
    calculateAllRoutes();
}
document.getElementById('case-study-btn')?.addEventListener('click', loadIeeeCaseStudy);
fetch('/api/region').then(r => (r.ok ? r.json() : null)).then(r => {
    if (!r) return;
    Object.assign(REGION, r);
    map.setView(REGION.center, REGION.zoom);
    const b = document.getElementById('case-study-btn');
    if (b) b.style.display = REGION.case_study ? '' : 'none';
}).catch(() => {});
