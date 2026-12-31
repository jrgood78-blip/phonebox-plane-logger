#!/usr/bin/env python3
"""Plane visit logger for the PhoneBox plane-radar add-on.

Runs beside radar.py (it does not modify it). Reads lat/lon/radius_km from
the add-on's config.json in this same folder, polls adsb.lol every 60 s
(with adsb.fi as a fallback if adsb.lol rate-limits), and records each
aircraft *visit* in planes.db (SQLite):

  - A visit starts when an aircraft (by permanent ICAO hex) first appears.
  - It ends after the aircraft has been absent for 10 minutes.
  - If the same hex comes back later, that's a new visit — so repeat
    visitors are just a COUNT away.

A visit is flagged "overhead" if the plane ever came within OVERHEAD_KM.

Usage:
  python3 plane_logger.py            # numbered menu (in a terminal)\n  python3 plane_logger.py menu       # same menu, explicitly
  python3 plane_logger.py top        # most frequent visitors
  python3 plane_logger.py recent     # latest visits
  python3 plane_logger.py today      # today's summary
  python3 plane_logger.py plane N123AB   # history for a tail number or hex
  python3 plane_logger.py special    # interesting planes (As Seen on TV, military...)
  python3 plane_logger.py --once     # one poll, print what it sees, no logging
  python3 plane_logger.py --self-test
"""

import csv
import io
import json
import math
import sqlite3
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "config.json"
DB_PATH = HERE / "planes.db"
POLL_SECS = 60
ABSENT_CLOSE_SECS = 600      # gone 10 minutes = visit over
OVERHEAD_KM = 15.0           # "actually overhead" ring
USER_AGENT = "phonebox-plane-logger/1.1 (personal use)"
ALERT_CSV = HERE / "plane-alert-db.csv"
ALERT_URL = "https://raw.githubusercontent.com/sdr-enthusiasts/plane-alert-db/main/plane-alert-db.csv"
ALERT_MAX_AGE = 7 * 86400


def load_config():
    cfg = json.loads(CONFIG.read_text())
    lat, lon = cfg.get("lat"), cfg.get("lon")
    if lat is None or lon is None:
        raise SystemExit(
            "config.json has no lat/lon yet — run the radar's install.py first."
        )
    radius_km = float(cfg.get("radius_km", 110))
    return float(lat), float(lon), radius_km


def haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def fetch_aircraft(lat, lon, radius_km):
    dist_nm = max(1, int(round(radius_km / 1.852)))
    # adsb.lol first; if it rate-limits (429), fall back to adsb.fi, which
    # serves the same data (note its URL needs the /api prefix). Only give
    # up if both fail.
    last_exc = None
    for base in ("https://api.adsb.lol/v2", "https://opendata.adsb.fi/api/v2"):
        url = f"{base}/lat/{lat}/lon/{lon}/dist/{dist_nm}"
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return data.get("ac") or data.get("aircraft") or []
        except Exception as exc:
            last_exc = exc
    raise last_exc


def open_db():
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS visits (
            id INTEGER PRIMARY KEY,
            hex TEXT NOT NULL,
            registration TEXT,
            type TEXT,
            callsign TEXT,
            first_seen INTEGER NOT NULL,
            last_seen INTEGER NOT NULL,
            ended_at INTEGER,
            closest_km REAL,
            lowest_ft INTEGER,
            overhead INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    cols = {r[1] for r in db.execute("PRAGMA table_info(visits)")}
    for col in ("category", "operator"):
        if col not in cols:
            db.execute(f"ALTER TABLE visits ADD COLUMN {col} TEXT")
    db.execute("CREATE INDEX IF NOT EXISTS idx_visits_hex ON visits(hex)")
    db.execute("CREATE INDEX IF NOT EXISTS idx_visits_first ON visits(first_seen)")
    db.commit()
    return db


def clean(value):
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def altitude_ft(ac):
    alt = ac.get("alt_baro")
    if alt is None or alt == "ground":
        return None
    try:
        return int(alt)
    except (TypeError, ValueError):
        return None


def load_alert_list():
    """Interesting-aircraft list (plane-alert-db), cached a week.

    Returns {hex: (category, operator)}. Empty dict if unavailable —
    logging still works without it.
    """
    try:
        fresh = ALERT_CSV.exists() and time.time() - ALERT_CSV.stat().st_mtime < ALERT_MAX_AGE
        if not fresh:
            req = urllib.request.Request(ALERT_URL, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=20) as resp:
                ALERT_CSV.write_bytes(resp.read())
        alerts = {}
        with ALERT_CSV.open(newline="", encoding="utf-8", errors="replace") as fh:
            for row in csv.reader(fh):
                if len(row) >= 10 and row[0] and not row[0].startswith("$"):
                    alerts[row[0].strip().lower()] = (clean(row[9]), clean(row[2]))
        return alerts
    except Exception as exc:
        print(f"plane-alert list unavailable ({exc}); logging without categories", flush=True)
        return {}


def process_poll(db, aircraft, home_lat, home_lon, now=None, alerts=None):
    """Fold one poll into the visits table. Returns (new_visits, closed)."""
    now = int(now if now is not None else time.time())
    seen = {}
    for ac in aircraft:
        hex_id = clean(ac.get("hex"))
        if not hex_id:
            continue
        hex_id = hex_id.lower().lstrip("~")
        lat, lon = ac.get("lat"), ac.get("lon")
        dist = None
        if lat is not None and lon is not None:
            dist = haversine_km(home_lat, home_lon, float(lat), float(lon))
        seen[hex_id] = (ac, dist)

    open_visits = {
        row["hex"]: row
        for row in db.execute("SELECT * FROM visits WHERE ended_at IS NULL")
    }

    new_visits = []
    for hex_id, (ac, dist) in seen.items():
        alt = altitude_ft(ac)
        overhead = 1 if (dist is not None and dist <= OVERHEAD_KM) else 0
        if hex_id in open_visits:
            row = open_visits[hex_id]
            closest = row["closest_km"]
            if dist is not None:
                closest = dist if closest is None else min(closest, dist)
            lowest = row["lowest_ft"]
            if alt is not None:
                lowest = alt if lowest is None else min(lowest, alt)
            category, operator = (alerts or {}).get(hex_id, (None, None))
            db.execute(
                """UPDATE visits SET last_seen=?, registration=COALESCE(?,registration),
                   type=COALESCE(?,type), callsign=COALESCE(?,callsign),
                   closest_km=?, lowest_ft=?, overhead=MAX(overhead,?),
                   category=COALESCE(?,category), operator=COALESCE(?,operator)
                   WHERE id=?""",
                (now, clean(ac.get("r")), clean(ac.get("t")),
                 clean(ac.get("flight")), closest, lowest, overhead,
                 category, operator, row["id"]),
            )
        else:
            prior = db.execute(
                "SELECT COUNT(*) AS n FROM visits WHERE hex=?", (hex_id,)
            ).fetchone()["n"]
            category, operator = (alerts or {}).get(hex_id, (None, None))
            db.execute(
                """INSERT INTO visits (hex, registration, type, callsign,
                   first_seen, last_seen, closest_km, lowest_ft, overhead,
                   category, operator)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (hex_id, clean(ac.get("r")), clean(ac.get("t")),
                 clean(ac.get("flight")), now, now, dist, alt, overhead,
                 category, operator),
            )
            new_visits.append((hex_id, ac, dist, prior))

    closed = 0
    for hex_id, row in open_visits.items():
        if hex_id not in seen and now - row["last_seen"] >= ABSENT_CLOSE_SECS:
            db.execute(
                "UPDATE visits SET ended_at=last_seen WHERE id=?", (row["id"],)
            )
            closed += 1
    db.commit()
    return new_visits, closed


def fmt_time(ts):
    return datetime.fromtimestamp(ts).strftime("%a %b %-d %-I:%M %p")


def describe(ac, dist):
    bits = [clean(ac.get("flight")) or clean(ac.get("r")) or clean(ac.get("hex"))]
    if clean(ac.get("t")):
        bits.append(clean(ac.get("t")))
    if clean(ac.get("r")) and clean(ac.get("flight")):
        bits.append(clean(ac.get("r")))
    if dist is not None:
        bits.append(f"{dist:.0f} km away")
    return " · ".join(bits)


def run_logger():
    lat, lon, radius_km = load_config()
    db = open_db()
    alerts = load_alert_list()
    alerts_loaded = time.time()
    print(f"plane logger: watching {radius_km:.0f} km around {lat},{lon} "
          f"({len(alerts)} interesting aircraft on file)", flush=True)
    backoff = 0  # seconds to wait after a failed poll; grows on repeats
    while True:
        started = time.time()
        try:
            if time.time() - alerts_loaded > 86400:
                alerts = load_alert_list()
                alerts_loaded = time.time()
            aircraft = fetch_aircraft(lat, lon, radius_km)
            new_visits, closed = process_poll(db, aircraft, lat, lon, alerts=alerts)
            for hex_id, ac, dist, prior in new_visits:
                tag = f" (visit #{prior + 1})" if prior else " (first time seen)"
                category, operator = alerts.get(hex_id, (None, None))
                star = f" ★ {category} — {operator}" if category else ""
                print(f"new: {describe(ac, dist)}{tag}{star}", flush=True)
            if closed:
                print(f"closed {closed} visit(s)", flush=True)
            backoff = 0
        except Exception as exc:  # keep running through network hiccups
            # Back off instead of hammering: 1 min, 2, 4, ... up to 30 min.
            # A 429 (rate limited) especially needs quiet time to clear.
            backoff = min(1800, max(60, backoff * 2))
            print(f"poll failed: {exc} — waiting {backoff // 60} min "
                  f"before retrying", flush=True)
            time.sleep(backoff)
            continue
        elapsed = time.time() - started
        time.sleep(max(1, POLL_SECS - elapsed))


def cmd_top(db, limit=20):
    rows = db.execute(
        """SELECT hex, MAX(registration) AS reg, MAX(type) AS type,
                  COUNT(*) AS visits, SUM(overhead) AS overhead_visits,
                  MIN(first_seen) AS first_seen, MAX(last_seen) AS last_seen,
                  MIN(closest_km) AS closest
           FROM visits GROUP BY hex ORDER BY visits DESC, last_seen DESC LIMIT ?""",
        (limit,),
    ).fetchall()
    if not rows:
        print("No visits logged yet — give it a little while.")
        return
    print("Most frequent visitors:")
    for r in rows:
        name = r["reg"] or r["hex"]
        print(
            f"  {r['visits']:>3} visits ({r['overhead_visits'] or 0} overhead)  "
            f"{name:<10} {r['type'] or '':<6} closest {r['closest']:.0f} km  "
            f"last {fmt_time(r['last_seen'])}"
        )


def cmd_recent(db, limit=20):
    rows = db.execute(
        "SELECT * FROM visits ORDER BY first_seen DESC LIMIT ?", (limit,)
    ).fetchall()
    if not rows:
        print("No visits logged yet.")
        return
    for r in rows:
        count = db.execute(
            "SELECT COUNT(*) AS n FROM visits WHERE hex=?", (r["hex"],)
        ).fetchone()["n"]
        name = r["callsign"] or r["registration"] or r["hex"]
        over = " OVERHEAD" if r["overhead"] else ""
        print(
            f"{fmt_time(r['first_seen'])}  {name:<10} {r['type'] or '':<6} "
            f"{r['registration'] or '':<8} closest "
            f"{r['closest_km']:.0f} km{over}  (visit #{count} for this plane)"
            if r["closest_km"] is not None else
            f"{fmt_time(r['first_seen'])}  {name}  (visit #{count} for this plane)"
        )


def cmd_today(db):
    start = int(datetime.now().replace(hour=0, minute=0, second=0,
                                       microsecond=0).timestamp())
    row = db.execute(
        """SELECT COUNT(*) AS visits, COUNT(DISTINCT hex) AS planes,
                  SUM(overhead) AS overhead
           FROM visits WHERE first_seen >= ?""",
        (start,),
    ).fetchone()
    total = db.execute(
        "SELECT COUNT(*) AS visits, COUNT(DISTINCT hex) AS planes FROM visits"
    ).fetchone()
    print(f"Today: {row['visits']} visits from {row['planes']} different planes "
          f"({row['overhead'] or 0} overhead).")
    print(f"All time: {total['visits']} visits from {total['planes']} planes.")


def cmd_plane(db, query):
    q = query.strip().lower()
    rows = db.execute(
        """SELECT * FROM visits WHERE lower(hex)=? OR lower(registration)=?
           ORDER BY first_seen""",
        (q, q),
    ).fetchall()
    if not rows:
        print(f"No visits found for {query}.")
        return
    first = rows[0]
    print(f"{first['registration'] or first['hex']} ({first['type'] or 'type unknown'}, "
          f"hex {first['hex']}): {len(rows)} visit(s)")
    for i, r in enumerate(rows, 1):
        over = ", overhead" if r["overhead"] else ""
        closest = f", closest {r['closest_km']:.0f} km" if r["closest_km"] is not None else ""
        print(f"  #{i} {fmt_time(r['first_seen'])} as {r['callsign'] or '—'}{closest}{over}")


def cmd_special(db, limit=30):
    rows = db.execute(
        """SELECT hex, MAX(registration) AS reg, MAX(type) AS type,
                  MAX(category) AS category, MAX(operator) AS operator,
                  COUNT(*) AS visits, SUM(overhead) AS overhead_visits,
                  MAX(last_seen) AS last_seen, MIN(closest_km) AS closest
           FROM visits WHERE category IS NOT NULL
           GROUP BY hex ORDER BY visits DESC, last_seen DESC LIMIT ?""",
        (limit,),
    ).fetchall()
    if not rows:
        print("No interesting-category planes logged yet.")
        return
    print("Interesting visitors:")
    for r in rows:
        print(
            f"  {r['visits']:>3} visits ({r['overhead_visits'] or 0} overhead)  "
            f"{(r['reg'] or r['hex']):<10} {r['type'] or '':<6} "
            f"★ {r['category']} — {r['operator'] or ''}  "
            f"last {fmt_time(r['last_seen'])}"
        )


def cmd_menu(db):
    """Numbered menu so `planes` is all you have to remember."""
    while True:
        print()
        print("Plane logger — pick one:")
        print("  1) Today\'s summary")
        print("  2) Recent visits")
        print("  3) Most frequent visitors")
        print("  4) Interesting planes (As Seen on TV, military...)")
        print("  5) Look up one plane (tail number or hex)")
        print("  q) Quit")
        try:
            choice = input("Number: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        print()
        if choice == "1":
            cmd_today(db)
        elif choice == "2":
            cmd_recent(db)
        elif choice == "3":
            cmd_top(db)
        elif choice == "4":
            cmd_special(db)
        elif choice == "5":
            try:
                query = input("Tail number or hex: ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                return
            if query:
                cmd_plane(db, query)
        elif choice in ("q", "quit", "exit", ""):
            return
        else:
            print("Pick 1-5, or q to quit.")


def self_test():
    import tempfile, os
    global DB_PATH
    tmp = tempfile.mkdtemp()
    DB_PATH = Path(tmp) / "test.db"
    db = open_db()
    home = (34.98, -80.55)  # near Monroe, NC
    t0 = 1_800_000_000
    plane = {"hex": "a1b2c3", "flight": "AAL123 ", "r": "N123AA", "t": "A321",
             "lat": 35.05, "lon": -80.55, "alt_baro": 8000}
    far = {"hex": "d4e5f6", "flight": "DAL9", "r": "N999DL", "t": "B739",
           "lat": 35.60, "lon": -80.55, "alt_baro": 35000}
    alerts = {'a1b2c3': ('As Seen on TV', 'Example Corp')}
    new, _ = process_poll(db, [plane, far], *home, now=t0, alerts=alerts)
    assert len(new) == 2 and all(prior == 0 for *_, prior in new), new
    # same planes again 15 s later: no new visits
    new, _ = process_poll(db, [plane, far], *home, now=t0 + 15)
    assert not new
    # plane leaves; after 10 absent minutes its visit closes
    _, closed = process_poll(db, [far], *home, now=t0 + 15 + 601)
    assert closed == 1, closed
    # it comes back the next day as a different flight: visit #2
    back = dict(plane, flight="AAL456")
    new, _ = process_poll(db, [back], *home, now=t0 + 86400)
    assert len(new) == 1 and new[0][3] == 1, new
    rows = db.execute("SELECT * FROM visits WHERE hex='a1b2c3'").fetchall()
    assert len(rows) == 2
    assert rows[0]["overhead"] == 1       # ~8 km away
    far_row = db.execute("SELECT * FROM visits WHERE hex='d4e5f6'").fetchone()
    assert far_row["overhead"] == 0       # ~69 km away
    assert rows[0]["category"] == "As Seen on TV" and rows[0]["operator"] == "Example Corp"
    print("self-test passed: visits, repeat detection, overhead ring all work.")


def main(argv):
    if argv and argv[0] == "--self-test":
        self_test()
        return
    if argv and argv[0] == "--once":
        lat, lon, radius_km = load_config()
        aircraft = fetch_aircraft(lat, lon, radius_km)
        print(f"{len(aircraft)} aircraft in range:")
        for ac in aircraft[:20]:
            dist = None
            if ac.get("lat") is not None:
                dist = haversine_km(lat, lon, float(ac["lat"]), float(ac["lon"]))
            print(" ", describe(ac, dist))
        return
    if argv:
        db = open_db()
        cmd = argv[0]
        if cmd == "top":
            cmd_top(db)
        elif cmd == "recent":
            cmd_recent(db)
        elif cmd == "today":
            cmd_today(db)
        elif cmd == "special":
            cmd_special(db)
        elif cmd == "menu":
            cmd_menu(db)
        elif cmd == "plane" and len(argv) > 1:
            cmd_plane(db, argv[1])
        else:
            print(__doc__)
        return
    if sys.stdin.isatty():
        cmd_menu(open_db())
    else:
        run_logger()


if __name__ == "__main__":
    main(sys.argv[1:])
