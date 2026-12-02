"""
apply_ui_fix.py - UI fixes for Smart Planner. Run from project folder:  python apply_ui_fix.py
 1. Risk badge: coloured pill on every route card (+ forces browser to reload main.js)
 2. Markers: Start = green circle A, End = red circle B, Obstacle = amber diamond with warning sign,
    plus a small legend. Existing obstacles (last 24 h) now load on the map.
 3. Clear: "Clear routes" (keeps A/B), "New trip" (resets everything), Esc key = clear routes.
Backups: *.bak2. Safe to run twice. Handles Windows CRLF.
"""
import os, re, shutil, sys

def read(p):
    raw = open(p, "r", encoding="utf-8", newline="").read()
    return raw.replace("\r\n", "\n"), "\r\n" in raw
def write(p, t, crlf):
    open(p, "w", encoding="utf-8", newline="").write(t.replace("\n", "\r\n") if crlf else t)
def need(cond, what):
    if not cond: sys.exit("ANCHOR NOT FOUND: " + what + "   (nothing written for any file)")

JS_BLOCK = r'''
// ── Distinct markers: A = start, B = end, diamond with warning sign = reported obstacle ──
const pinStyle = 'display:flex;align-items:center;justify-content:center;color:#fff;font:700 14px/1 sans-serif;border:3px solid #fff;box-shadow:0 2px 6px rgba(0,0,0,.45);';
const START_ICON = L.divIcon({ className: '', iconSize: [30, 30], iconAnchor: [15, 15], popupAnchor: [0, -15],
    html: `<div style="${pinStyle}width:30px;height:30px;border-radius:50%;background:#16a34a">A</div>` });
const END_ICON = L.divIcon({ className: '', iconSize: [30, 30], iconAnchor: [15, 15], popupAnchor: [0, -15],
    html: `<div style="${pinStyle}width:30px;height:30px;border-radius:50%;background:#dc2626">B</div>` });
const OBSTACLE_ICON = L.divIcon({ className: '', iconSize: [28, 28], iconAnchor: [14, 14], popupAnchor: [0, -14],
    html: `<div style="${pinStyle}width:28px;height:28px;border-radius:6px;background:#f59e0b;transform:rotate(45deg)"><span style="transform:rotate(-45deg)">⚠</span></div>` });

const obstacleLayer = L.layerGroup().addTo(map);
function addObstacleMarker(lat, lng, description) {
    const text = description ? ': ' + String(description).replace(/[<>&]/g, '') : '';
    L.marker([lat, lng], { icon: OBSTACLE_ICON, zIndexOffset: -100 }).addTo(obstacleLayer)
        .bindPopup('⚠ Reported obstacle' + text);
}
async function loadObstacles() {
    try {
        const res = await fetch('/api/obstacles');
        if (!res.ok) return;
        obstacleLayer.clearLayers();
        (await res.json()).forEach(o => addObstacleMarker(o.lat, o.lng, o.description));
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
'''

JS_CLEAR = r'''function clearRoutesOnly() {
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

'''

def patch_js(s):
    if "const START_ICON" in s:
        return s, "main.js already patched, skipped"
    m = re.search(r"^let latestRouteStats = \[\];\n", s, re.M); need(m, "let latestRouteStats = [];")
    s = s[:m.end()] + JS_BLOCK + s[m.end():]
    s, n1 = re.subn(r"(startMarker = L\.marker\(\[latlng\.lat, latlng\.lng\], \{ draggable: true)( \})", r"\1, icon: START_ICON\2", s); need(n1, "startMarker = L.marker(...)")
    s, n2 = re.subn(r"(endMarker = L\.marker\(\[latlng\.lat, latlng\.lng\], \{ draggable: true)( \})", r"\1, icon: END_ICON\2", s); need(n2, "endMarker = L.marker(...)")
    s, n3 = re.subn(r"L\.marker\(e\.latlng\)\.addTo\(map\)\.bindPopup\(description\);", "addObstacleMarker(e.latlng.lat, e.latlng.lng, description);", s); need(n3, "obstacle report marker")
    m = re.search(r"^async function calculateAllRoutes\(\) \{\n", s, re.M); need(m, "async function calculateAllRoutes")
    s = s[:m.start()] + JS_CLEAR + s[m.start():]
    m = re.search(r"^document\.getElementById\('calculate-routes'\)\?\.addEventListener\('click', calculateAllRoutes\);\n", s, re.M); need(m, "calculate-routes listener")
    s = s[:m.end()] + ("document.getElementById('clear-routes-btn')?.addEventListener('click', clearRoutesOnly);\n"
                       "document.getElementById('new-trip-btn')?.addEventListener('click', newTrip);\n"
                       "document.addEventListener('keydown', (e) => { if (e.key === 'Escape') clearRoutesOnly(); });\n") + s[m.end():]
    # risk must travel with each route
    if "risk: data.risk" not in s:
        s, n = re.subn(r"stats: data\.stats, segments:", "stats: data.stats, risk: data.risk, segments:", s); need(n, "routeStats.push stats")
    # risk pill on the card (replace old plain line if present, else add after Accessibility line)
    pill = "${route.risk ? riskPill(route.risk) : '<div style=\"opacity:.6;margin-top:6px\">🎲 Risk: no data</div>'}"
    old = re.search(r"^( *)\$\{route\.risk \? `<div>🎲 Obstacle risk.*\n", s, re.M)
    if old:
        s = s[:old.start()] + old.group(1) + pill + "\n" + s[old.end():]
    else:
        a = re.search(r"^( *)<div>⭐ Accessibility \$\{s\.accessibility_score\}/100</div>\n", s, re.M); need(a, "Accessibility line in card")
        s = s[:a.end()] + a.group(1) + pill + "\n" + s[a.end():]
    return s, "main.js patched"

def patch_html(s):
    if "clear-routes-btn" in s:
        return s, "index.html already patched, skipped"
    m = re.search(r"Calculate Routes\s*\n\s*</button>\n", s); need(m, "Calculate Routes button")
    btns = ('\n        <div style="display:flex;gap:8px;margin-top:8px">\n'
            '          <button id="clear-routes-btn" class="btn btn-ghost btn-sm" style="flex:1" title="Remove routes, keep A and B (Esc)">✕ Clear routes</button>\n'
            '          <button id="new-trip-btn" class="btn btn-ghost btn-sm" style="flex:1" title="Remove routes, A and B">↺ New trip</button>\n'
            '        </div>\n')
    s = s[:m.end()] + btns + s[m.end():]
    s, n = re.subn(r"url_for\('static', filename='js/main\.js'\)", "url_for('static', filename='js/main.js', v=4)", s); need(n, "main.js script tag")
    return s, "index.html patched"

def patch_app(s):
    if "/api/obstacles" in s:
        return s, "app.py already patched, skipped"
    ep = ("@app.route('/api/obstacles')\ndef api_obstacles():\n"
          "    \"\"\"Obstacles reported in the last 24 h, for map markers.\"\"\"\n"
          "    conn = sqlite3.connect('database.db')\n"
          "    rows = conn.execute(\"SELECT lat, lng, description FROM obstacles WHERE reported_at > ?\", (int(time.time()) - 86400,)).fetchall()\n"
          "    conn.close()\n"
          "    return jsonify([{\"lat\": r[0], \"lng\": r[1], \"description\": r[2]} for r in rows])\n\n\n")
    for anchor in ("@app.route('/api/risk')", "#Helper function for routes"):
        if anchor in s:
            return s.replace(anchor, ep + anchor, 1), "app.py patched"
    sys.exit("ANCHOR NOT FOUND: app.py (run apply_ml_patch.py first)")

jobs = [("static/js/main.js", patch_js), ("templates/index.html", patch_html), ("app.py", patch_app)]
done = []
for p, fn in jobs:
    if not os.path.exists(p): sys.exit(f"MISSING {p}. Run from project folder.")
    t, crlf = read(p); new, msg = fn(t); done.append((p, t, new, crlf, msg))
for p, old, new, crlf, msg in done:
    if new != old:
        shutil.copy(p, p + ".bak2"); write(p, new, crlf)
    print(msg)
print("DONE. Restart: python app.py   then hard refresh browser: Ctrl+Shift+R")