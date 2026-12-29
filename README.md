# river-flood-alerts

Telegram alerts for people living in flood-prone areas of Argentina: every new river gauge
reading, official weather warnings for your exact location, and heavy-rain heads-ups.
Runs for free on a GitHub Actions schedule, no server and no API keys.

## What you get

- **River level**: each new reading published by Prefectura Naval Argentina (every 3 hours)
  for the gauges you choose: level, 3 h and 24 h change, status, distance to the evacuation level.
- **Fast-rise and threshold warnings**: when the river rises more than `RISE_ALERT_CM` in one
  reading or crosses your own `LEVEL_ALERT`.
- **Official SMN warnings**: the SMN CAP feed is checked every 30 minutes and only warnings whose
  polygon covers your coordinates are sent (once per warning).
- **Rain**: short-term forecast from Open-Meteo in each river update, plus an alert when
  `RAIN_ALERT_MM` or more are expected in the next 3 hours.

## Setup

1. Fork or copy this repo (public repos get unlimited Actions minutes).
2. Create a Telegram bot with @BotFather and get your chat id.
3. Repository **secrets**: `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID` (comma-separated for several
   chats, e.g. a family group), `ALERT_LAT`, `ALERT_LON`.
4. Optional repository **variables**: `RIVER_PORTS` (default `FORMOSA,PILCOMAYO`, names exactly
   as in the Prefectura table), `LEVEL_ALERT` (meters), `RISE_ALERT_CM` (default 5),
   `RAIN_ALERT_MM` (default 15).
5. Run the workflow once from the Actions tab. That starts the chain: each run checks every
   30 minutes for about 5.5 hours and then starts the next one, because GitHub's own scheduler
   skips most short-interval cron runs. A cron every 3 hours restarts the chain if it breaks,
   and cancelling a run stops it.

State (already reported readings and warnings) lives in the Actions cache, so nothing is committed.

## Local use

```bash
ALERT_LAT=-26.18 ALERT_LON=-58.17 python3 river_alerts.py --dry-run
python3 -m unittest discover tests
```

## Data sources

- [Prefectura Naval Argentina – Altura de ríos](https://contenidosweb.prefecturanaval.gob.ar/alturas/) (it often blocks foreign IPs such as GitHub runners; then the same reading is taken from [RíoAlert](https://rioalert.com.ar), which also adds the INA forecast when available)
- [SMN Argentina – CAP warnings](https://ssl.smn.gob.ar/CAP/AR.php)
- [Open-Meteo](https://open-meteo.com/) (CC BY 4.0)

Data is raw and unofficial once relayed. In an emergency, follow Civil Defense instructions.

## License

MIT
