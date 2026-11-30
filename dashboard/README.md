# Paper Trading Desk (dashboard)

A private web page that shows what the `nse-*` skills did during a paper-trading
day: which skills ran and in what order, the strategy behind each pick, every
PASS/BLOCK from the risk check with its reason, the price chart with entry, stop
and target, and each paper trade's net P&L after charges.

It is a static page (`public/`) plus one data file, `public/data.json`, built
from your paper-trading folder. It never talks to a broker, holds no
credentials, and places nothing. Not financial advice.

## What it reads

`build.py` reads `NSE_DIR` (default `nse/`) and writes `public/data.json`:

| file | written by | shown as |
| --- | --- | --- |
| `runs/DATE/HHMM-brief.json` | `nse-brief/brief.py --write` | market checks and the picks table |
| `runs/DATE/events.jsonl` | `brief.py --write` and `nse-setup/runlog.py` | the decision log and pipeline counts |
| `state/journal.json` | `nse-ticket` | paper trades and net P&L |
| `log/DATE.json` (schema `nse-paper-log/1`) | a replayed day | scenarios, e.g. actual 2R vs what-if 3R |
| `candles/SYMBOL.csv` | the market-data step | price charts |
| `config.json` | you | only the limits and paper capital are copied |

Log a step that isn't a market check (an entry, an exit, a skip, an alert):

```bash
python3 nse-setup/runlog.py event --skill nse-entry --event entered --symbol INFY \
  --detail "bull flag triggered above 1176.45, 8 shares, stop 1166.65, target 1205.85"
```

Events: `scan`, `plan`, `sized`, `pass`, `block`, `watch`, `entered`, `skipped`,
`exited`, `alert`, `note`.

## Build and look at it locally

```bash
NSE_DIR=/path/to/nse python3 dashboard/build.py
cd dashboard/public && python3 -m http.server 8000   # open http://localhost:8000
```

`public/data.json` is git-ignored: your paper trades stay out of this public repo.

## Deploy

The Vercel project `paper-trading-desk` serves `public/` as static files with
Vercel Authentication on, so only your Vercel login can open it. To publish a
new day, rebuild `data.json` and redeploy the four files in `public/`
(`index.html`, `app.js`, `style.css`, `data.json`, plus `vercel.json`) with the
Vercel connector's `create_deployment` (target `production`, project
`paper-trading-desk`, no build step).
