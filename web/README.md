# Ripple website

The rider-facing site for Ripple: **My stop**, **Live map** and **Scoreboard**,
plus an About page. It's a static Next.js site (`output: "export"`). The whole
build is plain files that any static host can serve, and the browser fetches
Ripple's data as JSON.

```bash
cd web
npm install
npm run dev        # http://localhost:3000, using the made-up sample data
npm run check      # typecheck, lint, tests, production build → out/
```

## Pages

| Page | What it answers | Main pieces |
|---|---|---|
| `/` My stop | Will my bus be late, and should I take another one? | `StopSearch`, `StopBoard`, `ArrivalCard`, `RangeBar` |
| `/map/` Live map | Which streets are slow, and which crash matters most? | `SpeedMap` (MapLibre), incident ranking, forecast panel |
| `/scoreboard/` | Is Ripple actually better than CapMetro? | `LineChart`, grouped bars, losing days |
| `/about/` | How it works, and its limits | static |

Built for phones first: My stop is what people check while waiting outside.

## Data

The site reads the pipeline's exports. The shapes are in [`lib/api-types.ts`](lib/api-types.ts)
and are checked by [`tests/contract.test.ts`](tests/contract.test.ts).

| File | Used by |
|---|---|
| `stops.json` | stop search |
| `arrivals/{stop_id}.json` | My stop |
| `incidents.json` | crash alerts, Live map |
| `speeds.geojson` | Live map |
| `forecast/{segment_id}.json` | Live map street panel |
| `scoreboard.json` | Scoreboard |

Conventions: times are ISO-8601 UTC and shown in Austin time, speeds are mph,
durations are seconds unless a name ends in `_min`, and errors are
**predicted − actual**. `null` means "not known yet", and the UI says so rather
than hiding it.

Where the data comes from, decided at build time:

1. `NEXT_PUBLIC_RIPPLE_DATA_URL`, if set (for example the live API or an S3 folder)
2. `public/data/v1/`, if you ran `npm run sync-data` to copy in a real export from `../data/export/v1`
3. `public/sample/`, made-up data committed with the site. Every page shows a
   "Sample data" banner while it's in use.

`npm run sample` regenerates the sample from [`scripts/make-sample.mjs`](scripts/make-sample.mjs).
It's seeded, so the output is identical every time (CI checks this). It replays
the plan's example: a crash on Guadalupe near 24th, minutes before "now". Its
timestamps are shifted to the current time when loaded, so it always looks live.

## Rules the UI follows

These come from the project plan, and each one is tested in `tests/`:

- **Honest ranges.** Arrivals are shown as Ripple's 80% range ("9 to 14 min
  late"), always with CapMetro's own estimate and the timetable on the same bar.
- **Late data.** If bus data is more than 2 minutes old (or the export sets
  `data_late`), the site shows CapMetro's estimate and says why.
- **Incidents** are ranked by delay: rider-minutes if an export ever has them, otherwise
  bus-minutes lost from `crash_impact.json`. The two are never mixed in one ranking.
  Real exports have no ridership, so in practice it's bus-minutes. Ones not yet
  measured go last, newest first.
- **Map color** compares each street with its *usual* speed for the hour, not
  raw mph. Streets filled in from neighbors are dashed, so the map shows when
  it's guessing.
- **Scoreboard** compares on the same days only, weights days by trips, lists
  every day Ripple lost, and shows normal traffic and crashes separately.
- Ripple predictions are estimates, not from CapMetro or the City, and not for
  emergencies. The footer on every page says so. No CapMetro logos or trademarks.

## Design notes

- Color is used only where something is wrong. Streets at their usual speed are
  gray, and slowdowns use a single orange-red ramp, with separate light and
  dark steps that were checked for colorblind safety and contrast against each basemap.
- In charts, Ripple is blue and CapMetro is a neutral gray, with lines named at
  their ends, hover/keyboard tooltips, and a full data table. The small charts on the
  Commute, Network and Simulate pages are simpler: a text description and hover titles only.
- Status chips always pair color with an icon and a word.
- Light and dark themes follow the system setting. The basemap is from OpenFreeMap (no API key).

## Layout

```
app/          pages (My stop, map, scoreboard, about) and global styles
components/   UI pieces; SpeedMap and EngineMap hold the MapLibre code
lib/          data contract, fetching, and all display logic (pure, tested)
scripts/      sample generator, export sync, MapLibre worker copy
tests/        unit tests and the data-contract test
public/sample made-up data in the exact export shapes
```
