"""Small geometry helpers: TopoJSON decoding, centroids and point-in-polygon. No dependencies."""

def decode(topo, obj):
    """Yield (id, name, multipolygon_coords) for each geometry of a TopoJSON object."""
    (sx, sy), (tx, ty) = topo["transform"]["scale"], topo["transform"]["translate"]
    arcs = []
    for a in topo["arcs"]:
        x = y = 0; pts = []
        for dx, dy in a:
            x += dx; y += dy; pts.append([round(x * sx + tx, 3), round(y * sy + ty, 3)])
        arcs.append(pts)
    def ring(idx):
        out = []
        for i in idx:
            pts = arcs[i] if i >= 0 else arcs[~i][::-1]
            out.extend(pts if not out else pts[1:])
        return out
    for g in topo["objects"][obj]["geometries"]:
        if g["type"] == "Polygon": coords = [[ring(r) for r in g["arcs"]]]
        elif g["type"] == "MultiPolygon": coords = [[ring(r) for r in poly] for poly in g["arcs"]]
        else: continue
        yield g.get("id"), (g.get("properties") or {}).get("name"), coords

def _ring_area_centroid(r):
    a = cx = cy = 0.0
    for (x0, y0), (x1, y1) in zip(r, r[1:] + r[:1]):
        f = x0 * y1 - x1 * y0; a += f; cx += (x0 + x1) * f; cy += (y0 + y1) * f
    if abs(a) < 1e-12: return 0.0, (r[0][0], r[0][1])
    return abs(a) / 2, (cx / (3 * a), cy / (3 * a))

def centroid(multipolygon):
    """Centroid of the largest polygon, which is good enough to place a marker."""
    best = max((_ring_area_centroid(poly[0]) for poly in multipolygon), key=lambda t: t[0])
    return round(best[1][0], 4), round(best[1][1], 4)

def _in_ring(x, y, r):
    inside = False
    for (x0, y0), (x1, y1) in zip(r, r[1:] + r[:1]):
        if (y0 > y) != (y1 > y) and x < (x1 - x0) * (y - y0) / (y1 - y0) + x0: inside = not inside
    return inside

def contains(geometry, x, y):
    """True when a GeoJSON Polygon or MultiPolygon contains the point. Holes are ignored."""
    polys = geometry["coordinates"] if geometry["type"] == "MultiPolygon" else [geometry["coordinates"]]
    return any(_in_ring(x, y, poly[0]) for poly in polys if poly)

def km(lon1, lat1, lon2, lat2):
    """Great-circle distance in kilometres."""
    import math
    p1, p2, dl = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371.0 * 2 * math.asin(min(1.0, math.sqrt(a)))

def polygons(geometry):
    """The outer rings of a GeoJSON Polygon, MultiPolygon, GeometryCollection or FeatureCollection, as a list of rings."""
    if not geometry: return []
    t = geometry.get("type")
    if t == "Polygon": return [geometry["coordinates"][0]] if geometry.get("coordinates") else []
    if t == "MultiPolygon": return [poly[0] for poly in geometry.get("coordinates") or [] if poly]
    if t == "GeometryCollection": return [r for g in geometry.get("geometries") or [] for r in polygons(g)]
    if t == "FeatureCollection": return [r for f in geometry.get("features") or [] for r in polygons(f.get("geometry"))]
    if t == "Feature": return polygons(geometry.get("geometry"))
    return []

def inside(geometry, x, y):
    """True when any outer ring of the geometry contains the point. Holes are ignored."""
    return any(_in_ring(x, y, r) for r in polygons(geometry))

def ring_km(ring, x, y):
    """Distance in kilometres from a point to the nearest corner of a ring: rough, and enough to order what is near an area."""
    return min((km(x, y, px, py) for px, py in ring), default=None)
