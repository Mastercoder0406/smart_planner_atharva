"""
apply_map_fix.py - route line now starts/ends exactly at the A/B markers (no overshoot past them).
Run from project folder:  python apply_map_fix.py        (safe to run twice, backup main.js.bak4, handles CRLF)
Why: the graph only has nodes at intersections, so the routed path starts/ends at the nearest NODE, which can lie
beyond the marker you placed. This trims the overshoot at both ends and draws a dashed link marker -> road.
"""
import os, re, shutil, sys
p = os.path.join("static", "js", "main.js")
if not os.path.exists(p): sys.exit("Run from the project folder (static/js/main.js not found)")
raw = open(p, "r", encoding="utf-8", newline="").read(); crlf = "\r\n" in raw; s = raw.replace("\r\n", "\n")
if "trimRouteToMarkers" in s: sys.exit("main.js already patched, skipped")

HELPERS = r'''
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
'''
m = re.search(r"^let routeLayers = \{[^\n]*\};\n", s, re.M)
if not m: sys.exit("ANCHOR NOT FOUND: let routeLayers = {...};")
s = s[:m.end()] + HELPERS + s[m.end():]

m = re.search(r"( *)const polyline = L\.polyline\(data\.route, \{\n(.*?)\}\)\.addTo\(map\);\n", s, re.S)
if not m: sys.exit("ANCHOR NOT FOUND: const polyline = L.polyline(data.route ...")
ind = m.group(1)
new = (f"{ind}const fit = trimRouteToMarkers(data.route, startMarker && startMarker.getLatLng(), endMarker && endMarker.getLatLng());\n"
       f"{ind}const polyline = L.polyline(fit.coords, {{\n{m.group(2)}}}).addTo(map);\n"
       f"{ind}fit.links.forEach(l => L.polyline(l, {{ color: '#94a3b8', weight: 3, dashArray: '4 6', opacity: 0.9, interactive: false }}).addTo(connectorLayer));\n")
s = s[:m.start()] + new + s[m.end():]

m = re.search(r"(function clearAllRoutes\(\) \{\n)", s)
if not m: sys.exit("ANCHOR NOT FOUND: function clearAllRoutes")
s = s[:m.end()] + "    connectorLayer.clearLayers();\n" + s[m.end():]

shutil.copy(p, p + ".bak4")
open(p, "w", encoding="utf-8", newline="").write(s.replace("\n", "\r\n") if crlf else s)
print("main.js patched. Hard refresh browser: Ctrl+Shift+R")
