# PhoneBox Plane Logger

A sidecar for the [PhoneBox plane radar](https://github.com/christophe034/phonebox-plane-radar)
add-on that remembers every aircraft that flies through your radar area — and
counts how many times the same plane comes back.

The radar shows you who is overhead *now*. This logs who has *been by*:

- Each aircraft is identified by its permanent ICAO hex code, so repeat
  visits by the same airframe are counted even when the flight number changes.
- A "visit" starts when a plane first appears and closes after it has been
  absent for 10 minutes. If it returns later, that is visit #2, #3, ...
- Visits within 15 km are flagged **OVERHEAD**, so the wide radar ring
  (which can cover half a city) does not drown out the planes that actually
  flew over your house.
- Interesting aircraft are tagged with their category and operator from
  [plane-alert-db](https://github.com/sdr-enthusiasts/plane-alert-db) —
  "As Seen on TV" company jets, military, police, air ambulances, historic
  aircraft, and more.

It runs as its own systemd user service and never touches `radar.py`, so
updating the radar add-on will not break it. Pure Python 3 standard library,
no dependencies.

## Install

You need the plane radar add-on already set up, with its `config.json`
containing your `lat`, `lon`, and `radius_km`. The logger reads the same
config, so there is nothing extra to configure.

```bash
git clone https://github.com/<your-username>/phonebox-plane-logger.git
cd phonebox-plane-logger
bash install.sh
```

The installer expects the radar at
`~/Phone-box-plugins/phonebox-plane-radar-master/`. If yours lives
somewhere else, pass the path:

```bash
bash install.sh /path/to/phonebox-plane-radar-master
```

It backs up `radar.py` (timestamped, just in case), copies
`plane_logger.py` beside it, and enables a `phonebox-plane-logger`
systemd user service that starts at login.

## Usage

Run these from the radar folder (that is where `planes.db` lives):

```bash
cd ~/Phone-box-plugins/phonebox-plane-radar-master
python3 plane_logger.py today          # today's summary
python3 plane_logger.py top            # most frequent visitors
python3 plane_logger.py recent         # latest visits
python3 plane_logger.py special        # interesting planes only
python3 plane_logger.py plane N123AB   # one plane's history (tail or hex)
```

Tip: add an alias so you can run it from anywhere —

```bash
alias planes='cd ~/Phone-box-plugins/phonebox-plane-radar-master && python3 plane_logger.py'
```

Then it is just `planes today`, `planes special`, and so on.

## How it works

Every 15 seconds the logger asks [adsb.lol](https://adsb.lol) for aircraft
within your configured radius and updates a small SQLite database
(`planes.db`): first/last seen, closest approach, lowest altitude, overhead
flag, and category/operator when the plane is on the plane-alert-db list
(downloaded once a week and cached).

## Privacy note

Your `config.json` contains your home coordinates and `planes.db` contains
your location's traffic history. The included `.gitignore` keeps both (and
the cached plane-alert-db list) out of git. Do not commit them.

## Credits

- Aircraft data: [adsb.lol](https://adsb.lol) (ODbL)
- Interesting-aircraft categories:
  [plane-alert-db](https://github.com/sdr-enthusiasts/plane-alert-db) (ODbL)
- Built to sit beside
  [christophe034/phonebox-plane-radar](https://github.com/christophe034/phonebox-plane-radar)

## License

MIT — see [LICENSE](LICENSE).
