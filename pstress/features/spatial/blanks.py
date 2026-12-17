"""Blanks of the spatial feature: shapes and search windows.

Cartesian (SRID 0) coordinates are 0-100, whole numbers 3 times in 5, so
shapes and windows often share edges and corners. Geographic (SRID 4326)
coordinates are written latitude first (MySQL's axis order for 4326), within
a small area so searches hit rows.
"""

from pstress_ext.template import blank


def _c(rng, lo=0, hi=100):
    return rng.randint(lo, hi) if rng.random() < 0.6 else round(rng.uniform(lo, hi), 3)


def _rect(rng, lo=0, hi=100, span=30):
    x, y = _c(rng, lo, hi - 1), _c(rng, lo, hi - 1)
    w, h = _c(rng, 1, span), _c(rng, 1, span)
    return [(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)]


def _wkt_ring(pts):
    return ", ".join(f"{a} {b}" for a, b in pts)


def _geo(rng):
    """latitude, longitude in a 2 x 2 degree area"""
    return round(rng.uniform(40, 42), 4), round(rng.uniform(10, 12), 4)


@blank("point")
def point(b):
    """{point}: a Cartesian point (SRID 0); {point:geo} a geographic one (SRID 4326)."""
    if b.arg == "geo":
        lat, lon = _geo(b.rng)
        return f"ST_GeomFromText('POINT({lat} {lon})', 4326)"
    return f"ST_GeomFromText('POINT({_c(b.rng)} {_c(b.rng)})', 0)"


@blank("shape")
def shape(b):
    """{shape}: a point, line string or polygon (SRID 0); {shape:odd} a
    degenerate one (zero-area polygon, zero-length line, repeated points,
    huge coordinates)."""
    rng = b.rng
    if b.arg == "odd":
        x, y = _c(rng), _c(rng)
        wkt = rng.choice([
            f"POLYGON(({x} {y}, {x + 5} {y}, {x + 10} {y}, {x} {y}))",          # zero area
            f"LINESTRING({x} {y}, {x} {y})",                                    # zero length
            f"POLYGON(({x} {y}, {x} {y}, {x + 5} {y}, {x + 5} {y + 5}, {x} {y + 5}, {x} {y}))",
            f"POINT({rng.choice(['1e15', '-1e15', '0.000001'])} {y})",
            f"MULTIPOINT(({x} {y}), ({x} {y}), ({x + 1} {y + 1}))",
            f"GEOMETRYCOLLECTION(POINT({x} {y}), LINESTRING({x} {y}, {x + 3} {y + 3}))",
        ])
        return f"ST_GeomFromText('{wkt}', 0)"
    kind = rng.random()
    if kind < 0.5:
        return f"ST_GeomFromText('POINT({_c(rng)} {_c(rng)})', 0)"
    if kind < 0.75:
        pts = [(_c(rng), _c(rng)) for _ in range(rng.randint(2, 4))]
        return f"ST_GeomFromText('LINESTRING({_wkt_ring(pts)})', 0)"
    return f"ST_GeomFromText('POLYGON(({_wkt_ring(_rect(rng, span=15))}))', 0)"


@blank("window")
def window(b):
    """{window}: a rectangle to search in (SRID 0); {window:geo} one in
    latitude/longitude (SRID 4326)."""
    if b.arg == "geo":
        lat, lon = _geo(b.rng)
        h, w = round(b.rng.uniform(0.05, 0.8), 3), round(b.rng.uniform(0.05, 0.8), 3)
        ring = [(lat, lon), (lat + h, lon), (lat + h, lon + w), (lat, lon + w), (lat, lon)]
        return f"ST_GeomFromText('POLYGON(({_wkt_ring(ring)}))', 4326)"
    return f"ST_GeomFromText('POLYGON(({_wkt_ring(_rect(b.rng))}))', 0)"
