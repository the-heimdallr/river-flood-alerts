"""River level and weather alerts for flood-prone areas in Argentina, delivered by Telegram.

Sources (all public, no API keys):
- River gauges: Prefectura Naval Argentina "Altura de ríos" table (updated every 3 hours).
- Official weather warnings: SMN Argentina CAP feed, filtered by point-in-polygon.
- Short-term rain forecast: Open-Meteo.

Configuration comes from environment variables (see README). State is kept in a small
JSON file so each reading or warning is reported only once.
Standard library only.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

PNA_URL = "https://contenidosweb.prefecturanaval.gob.ar/alturas/"
SMN_CAP_RSS = "https://ssl.smn.gob.ar/CAP/AR.php"
# The feed answers either RSS or an HTML page with the same links, so links are taken by pattern.
CAP_LINK = re.compile(r"https?://[^\s\"'<>]+/xml_generados/[^\s\"'<>]+\.xml")
OPEN_METEO = "https://api.open-meteo.com/v1/forecast"
USER_AGENT = "Mozilla/5.0 (river-flood-alerts)"
TZ_AR = timezone(timedelta(hours=-3))
MONTHS = {m: i for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}
CAP_NS = {"cap": "urn:oasis:names:tc:emergency:cap:1.2"}
SEVERITY_ES = {"Minor": "amarilla", "Moderate": "naranja", "Severe": "roja", "Extreme": "roja"}
HISTORY_LEN = 24  # readings kept per gauge (3 days at one reading every 3 hours)


# ---------------------------------------------------------------- HTTP

def fetch(url: str, timeout: int = 25, tries: int = 3) -> bytes:
    """GET with retries for transient failures (5xx, 429, network errors), with backoff."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code < 500 and exc.code != 429 or attempt == tries - 1:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == tries - 1:
                raise
        time.sleep(2 * 2 ** attempt)
    raise AssertionError("unreachable")


# ---------------------------------------------------------------- river gauges

def parse_pna_datetime(text: str) -> datetime | None:
    """'28/DEC/26 - 1800' -> aware datetime in Argentina time."""
    m = re.match(r"\s*(\d{2})/([A-Z]{3})/(\d{2})\s*-\s*(\d{2})(\d{2})", text or "")
    if not m or m.group(2) not in MONTHS:
        return None
    day, mon, year, hh, mm = m.groups()
    return datetime(2000 + int(year), MONTHS[mon], int(day), int(hh), int(mm), tzinfo=TZ_AR)


def _num(text: str) -> float | None:
    try:
        return float(text.strip().replace(",", "."))
    except (ValueError, AttributeError):
        return None


def parse_pna_table(page: str) -> dict[str, dict]:
    """Return {PORT: {river, level, change, time, status, alert, evacuation}} from the PNA page."""
    gauges: dict[str, dict] = {}
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page, flags=re.S | re.I):
        port = re.search(r'<th[^>]*data-label="Puerto:"[^>]*>(.*?)</th>', row, flags=re.S)
        if not port:
            continue
        cells = {
            label: re.sub(r"<[^>]+>", "", value).strip()
            for label, value in re.findall(r'<td[^>]*data-label="([^"]+)"[^>]*>(.*?)</td>', row, flags=re.S)
        }
        name = html.unescape(port.group(1)).strip().upper()
        level = _num(cells.get("Ultimo Registro:", ""))
        if level is None:
            continue
        gauges[name] = {
            "river": html.unescape(cells.get("Río:", "")).strip(),
            "level": level,
            "change": _num(cells.get("Variacion", "")),
            "time": cells.get("Fecha Hora:", "").strip(),
            "status": html.unescape(cells.get("Estado:", "")).strip(),
            "alert": _num(cells.get("Alerta:", "")),
            "evacuation": _num(cells.get("Evacuación:", "")),
        }
    return gauges


RIOALERT_URL = "https://rioalert.com.ar/puertos/{slug}"
RIOALERT_SLUGS = {"PILCOMAYO": "pilcomayo-clorinda"}  # PNA name -> RíoAlert slug when they differ
RIOALERT_DESC = re.compile(
    r"Hoy ([\d,]+) m \((\d{2})/(\d{2}) (\d{2}):(\d{2}), [^)]+\), ([^.]+)\. "
    r"Alerta ([\d,]+) m · evacuación ([\d,]+) m\.(?: INA: ([\d,]+) m para el (\d{2}/\d{2})\.)?")


def parse_rioalert(page: str, today: datetime) -> dict | None:
    """Parse a RíoAlert port page (it relays the same Prefectura reading) into a gauge dict."""
    desc = re.search(r'<meta name="description" content="([^"]*)"', page)
    m = RIOALERT_DESC.search(html.unescape(desc.group(1))) if desc else None
    if not m:
        return None
    level, day, mon, hh, mm, trend, alert, evac, ina, ina_day = m.groups()
    year = today.year - (1 if int(mon) > today.month + 1 else 0)
    when = datetime(year, int(mon), int(day), int(hh), int(mm), tzinfo=TZ_AR)
    river = re.search(r"Altura del río ([^<]+?) en ", page)
    gauge = {
        "river": river.group(1) if river else "",
        "level": _num(level),
        "change": None,  # computed from the previous reading
        "time": when.strftime("%d/") + list(MONTHS)[when.month - 1] + when.strftime("/%y - %H%M"),
        "status": trend.strip().upper(),
        "alert": _num(alert),
        "evacuation": _num(evac),
        "source": "RíoAlert (dato de Prefectura)",
    }
    if ina:
        gauge["forecast"] = f"{_num(ina):.2f} m para el {ina_day}"
    return gauge


def fetch_gauges(cfg: dict) -> tuple[dict[str, dict], str]:
    """Prefectura first; if it does not answer (it blocks many foreign IPs), RíoAlert per port."""
    try:
        return parse_pna_table(fetch(PNA_URL, timeout=10).decode("utf-8", "replace")), PNA_URL
    except Exception as exc:  # noqa: BLE001
        print(f"Prefectura unavailable ({type(exc).__name__}), using RíoAlert", file=sys.stderr)
    gauges, now = {}, datetime.now(TZ_AR)
    for port in cfg["ports"]:
        slug = RIOALERT_SLUGS.get(port, port.lower().replace(" ", "-"))
        try:
            g = parse_rioalert(fetch(RIOALERT_URL.format(slug=slug)).decode("utf-8", "replace"), now)
        except Exception as exc:  # noqa: BLE001
            print(f"RíoAlert {slug}: {type(exc).__name__}", file=sys.stderr)
            continue
        if g:
            gauges[port] = g
    if not gauges:
        raise RuntimeError("no river source answered")
    return gauges, "https://rioalert.com.ar"


def change_over(history: list[list], hours: int, now_time: datetime) -> float | None:
    """Level change versus the reading closest to `hours` ago, from [[iso, level], ...]."""
    target = now_time - timedelta(hours=hours)
    best = None
    for iso, level in history:
        t = datetime.fromisoformat(iso)
        if t <= target + timedelta(minutes=90) and (best is None or abs(t - target) < abs(best[0] - target)):
            best = (t, level)
    if best is None or abs(best[0] - target) > timedelta(hours=2):
        return None
    current = next((lvl for iso, lvl in history if datetime.fromisoformat(iso) == now_time), None)
    return None if current is None else round(current - best[1], 2)


def fmt_cm(meters: float | None) -> str:
    if meters is None:
        return "s/d"
    cm = round(meters * 100)
    return f"{cm:+d} cm"


def river_message(port: str, g: dict, history: list[list], when: datetime) -> str:
    d24 = change_over(history, 24, when)
    lines = [
        f"🌊 Río {g['river'].title()} en {port.title()}: {g['level']:.2f} m",
        f"   {fmt_cm(g['change'])} en 3 h · {fmt_cm(d24)} en 24 h · {when:%d/%m %H:%M}",
        f"   Estado: {g['status'].lower()}",
    ]
    if g.get("evacuation") is not None:
        over = g["level"] - g["evacuation"]
        ref = f"   Evacuación {g['evacuation']:.2f} m"
        if over > 0:
            ref += f" (está {over:.2f} m por encima)"
        lines.append(ref)
    if g.get("forecast"):
        lines.append(f"   Pronóstico INA: {g['forecast']}")
    return "\n".join(lines)


def check_river(state: dict, cfg: dict, page: str | None = None) -> list[str]:
    if page is not None:
        gauges, source = parse_pna_table(page), PNA_URL
    else:
        gauges, source = fetch_gauges(cfg)
    rivers = state.setdefault("rivers", {})
    blocks, warnings = [], []
    for port in cfg["ports"]:
        g = gauges.get(port)
        if not g:
            warnings.append(f"⚠️ No encontré la escala {port} en la tabla de Prefectura.")
            continue
        when = parse_pna_datetime(g["time"])
        if when is None:
            continue
        st = rivers.setdefault(port, {"history": []})
        if st.get("last_time") == when.isoformat():
            continue  # already reported
        st["history"] = ([h for h in st["history"] if h[0] != when.isoformat()]
                         + [[when.isoformat(), g["level"]]])[-HISTORY_LEN:]
        st["last_time"] = when.isoformat()
        if g["change"] is None and len(st["history"]) > 1:
            g["change"] = round(g["level"] - st["history"][-2][1], 2)
        blocks.append(river_message(port, g, st["history"], when))
        if g["change"] is not None and g["change"] * 100 >= cfg["rise_alert_cm"]:
            warnings.append(f"🚨 {port.title()}: subió {fmt_cm(g['change'])} en 3 horas.")
        limit = cfg.get("level_alert")
        prev = st.get("prev_level")
        if limit and g["level"] >= limit and (prev is None or prev < limit):
            warnings.append(f"🚨 {port.title()} pasó los {limit:.2f} m que marcaste como límite.")
        st["prev_level"] = g["level"]
    if not blocks and not warnings:
        return []
    label = "Prefectura Naval" if source == PNA_URL else "RíoAlert, con datos de Prefectura Naval"
    return ["\n\n".join(warnings + blocks + [f"Fuente: {label} · {source}"])]


# ---------------------------------------------------------------- SMN warnings

def point_in_polygon(lat: float, lon: float, polygon: list[tuple[float, float]]) -> bool:
    inside = False
    j = len(polygon) - 1
    for i, (yi, xi) in enumerate(polygon):
        yj, xj = polygon[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def parse_polygon(text: str) -> list[tuple[float, float]]:
    points = []
    for pair in (text or "").split():
        try:
            lat, lon = pair.split(",")
            points.append((float(lat), float(lon)))
        except ValueError:
            continue
    return points


def cap_matches(xml_bytes: bytes, lat: float, lon: float, now: datetime) -> dict | None:
    """Return warning info if the CAP alert is current and covers the point, else None."""
    root = ET.fromstring(xml_bytes)
    for info in root.findall("cap:info", CAP_NS):
        expires = info.findtext("cap:expires", default="", namespaces=CAP_NS)
        try:
            if expires and datetime.fromisoformat(expires) < now:
                continue
        except ValueError:
            pass
        for area in info.findall("cap:area", CAP_NS):
            for poly in area.findall("cap:polygon", CAP_NS):
                if point_in_polygon(lat, lon, parse_polygon(poly.text or "")):
                    return {
                        "event": info.findtext("cap:event", default="Aviso", namespaces=CAP_NS),
                        "severity": info.findtext("cap:severity", default="", namespaces=CAP_NS),
                        "onset": info.findtext("cap:onset", default="", namespaces=CAP_NS),
                        "expires": expires,
                        "description": info.findtext("cap:description", default="", namespaces=CAP_NS),
                        "instruction": info.findtext("cap:instruction", default="", namespaces=CAP_NS),
                    }
    return None


def _short_time(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).astimezone(TZ_AR).strftime("%d/%m %H:%M")
    except ValueError:
        return iso or "?"


def smn_message(w: dict) -> str:
    color = SEVERITY_ES.get(w["severity"], "")
    head = f"⛈️ Alerta {color} del SMN por {w['event'].lower()}" if color else f"⛈️ Aviso del SMN: {w['event']}"
    text = [head, f"Desde {_short_time(w['onset'])} hasta {_short_time(w['expires'])}", "", w["description"]]
    if w["instruction"]:
        text += ["", w["instruction"]]
    text += ["", "https://www.smn.gob.ar/alertas"]
    return "\n".join(text)


def cap_links(feed: str) -> list[str]:
    """CAP file links in feed order, without duplicates (works for the RSS and the HTML page)."""
    return list(dict.fromkeys(html.unescape(m) for m in CAP_LINK.findall(feed)))


def check_smn(state: dict, cfg: dict) -> list[str]:
    if cfg["lat"] is None:
        return []
    now = datetime.now(timezone.utc)
    links = cap_links(fetch(SMN_CAP_RSS).decode("utf-8", "replace"))
    if not links:  # an error page instead of the list: try once more
        time.sleep(5)
        links = cap_links(fetch(SMN_CAP_RSS).decode("utf-8", "replace"))
    seen: dict[str, bool] = state.get("cap_seen", {})
    # The same warning is often published in several CAP files: dedupe by content.
    sent: dict[str, str] = {k: v for k, v in state.get("smn_sent", {}).items()
                            if datetime.fromisoformat(v) > now}
    new_seen, messages = {}, []
    for link in links:
        if not link:
            continue
        if link in seen:
            new_seen[link] = seen[link]
            continue
        try:
            w = cap_matches(fetch(link, timeout=15), cfg["lat"], cfg["lon"], now)
        except Exception as exc:  # noqa: BLE001 - one bad file must not stop the rest
            # Not marked as seen, so the next run tries it again.
            print(f"CAP skipped ({type(exc).__name__} {getattr(exc, 'code', '')}): {link}", file=sys.stderr)
            continue
        new_seen[link] = w is not None
        if w:
            key = "|".join((w["event"], w["severity"], w["onset"], w["expires"]))
            if key in sent:
                continue
            try:
                sent[key] = datetime.fromisoformat(w["expires"]).astimezone(timezone.utc).isoformat()
            except ValueError:
                sent[key] = (now + timedelta(days=1)).isoformat()
            messages.append(smn_message(w))
    state["cap_seen"] = new_seen  # forget alerts no longer in the feed
    state["smn_sent"] = sent
    return messages


# ---------------------------------------------------------------- rain forecast

def rain_summary(cfg: dict) -> tuple[str, float]:
    params = urllib.parse.urlencode({
        "latitude": cfg["lat"], "longitude": cfg["lon"],
        "current": "temperature_2m,precipitation",
        "hourly": "precipitation,precipitation_probability",
        "forecast_days": 2, "timezone": "America/Argentina/Buenos_Aires",
    })
    data = json.loads(fetch(f"{OPEN_METEO}?{params}"))
    hourly = data["hourly"]
    now = datetime.now(TZ_AR).replace(minute=0, second=0, microsecond=0, tzinfo=None)
    rows = [(datetime.fromisoformat(t), p or 0.0, pr or 0)
            for t, p, pr in zip(hourly["time"], hourly["precipitation"], hourly["precipitation_probability"])]
    nxt6 = [r for r in rows if now <= r[0] < now + timedelta(hours=6)]
    nxt3 = sum(p for t, p, _ in nxt6 if t < now + timedelta(hours=3))
    total6 = sum(p for _, p, _ in nxt6)
    maxprob = max((pr for _, _, pr in nxt6), default=0)
    cur = data.get("current", {})
    line = (f"🌦️ Ahora {cur.get('temperature_2m', '?')} °C. Lluvia prevista próximas 6 h: "
            f"{total6:.1f} mm (probabilidad máx. {maxprob}%)")
    return line, nxt3


def check_rain(state: dict, cfg: dict) -> tuple[str | None, list[str]]:
    if cfg["lat"] is None:
        return None, []
    line, next3 = rain_summary(cfg)
    alerts = []
    last = state.get("rain_alert_at")
    recent = last and datetime.now(timezone.utc) - datetime.fromisoformat(last) < timedelta(hours=6)
    if next3 >= cfg["rain_alert_mm"] and not recent:
        alerts.append(f"☔ Se esperan {next3:.0f} mm de lluvia en las próximas 3 horas.\n{line}")
        state["rain_alert_at"] = datetime.now(timezone.utc).isoformat()
    return line, alerts


# ---------------------------------------------------------------- Telegram and main

def send_telegram(text: str, cfg: dict) -> bool:
    ok = True
    url = f"https://api.telegram.org/bot{cfg['token']}/sendMessage"
    for chat in cfg["chats"]:
        body = urllib.parse.urlencode(
            {"chat_id": chat, "text": text[:4000], "disable_web_page_preview": "true"}).encode()
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=body), timeout=20) as r:
                ok = ok and bool(json.load(r).get("ok"))
        except Exception as exc:  # noqa: BLE001 - never print the URL, it carries the token
            print(f"Telegram send failed: {type(exc).__name__}", file=sys.stderr)
            ok = False
    return ok


def load_config() -> dict:
    def fnum(name: str) -> float | None:
        value = os.environ.get(name, "").strip()
        return float(value) if value else None
    return {
        "token": os.environ.get("TELEGRAM_TOKEN", "").strip(),
        "chats": [c.strip() for c in os.environ.get("TELEGRAM_CHAT_ID", "").split(",") if c.strip()],
        "ports": [p.strip().upper() for p in (os.environ.get("RIVER_PORTS") or "FORMOSA,PILCOMAYO").split(",") if p.strip()],
        "lat": fnum("ALERT_LAT"),
        "lon": fnum("ALERT_LON"),
        "rise_alert_cm": fnum("RISE_ALERT_CM") or 5,
        "level_alert": fnum("LEVEL_ALERT"),
        "rain_alert_mm": fnum("RAIN_ALERT_MM") or 15,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--state", default=os.environ.get("STATE_FILE", "state/state.json"))
    ap.add_argument("--dry-run", action="store_true", help="print messages, do not send or save state")
    args = ap.parse_args(argv)
    cfg = load_config()
    if not args.dry_run and (not cfg["token"] or not cfg["chats"]):
        print("Missing TELEGRAM_TOKEN or TELEGRAM_CHAT_ID", file=sys.stderr)
        return 2
    state_path = Path(args.state)
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    first_run = not state

    messages: list[str] = []
    errors: list[str] = []
    for name, check in (("river", check_river), ("smn", check_smn)):
        try:
            messages += check(state, cfg)
        except Exception as exc:  # noqa: BLE001 - report and continue with the other sources
            errors.append(f"{name}: {type(exc).__name__}: {exc}")
    try:
        rain_line, rain_alerts = check_rain(state, cfg)
    except Exception as exc:  # noqa: BLE001
        rain_line, rain_alerts = None, []
        errors.append(f"rain: {type(exc).__name__}: {exc}")
    if rain_line and messages and messages[0].startswith(("🌊", "🚨", "⚠️")):
        messages[0] = messages[0].replace("\n\nFuente:", f"\n\n{rain_line}\n\nFuente:", 1)
    messages = rain_alerts + messages
    if first_run and messages:
        messages[0] = "✅ Monitoreo activado: te aviso cada dato nuevo del río, las alertas del SMN y la lluvia fuerte.\n\n" + messages[0]

    for msg in messages:
        if args.dry_run:
            print(msg, end="\n-----\n")
        elif not send_telegram(msg, cfg):
            errors.append("telegram send failed")
    for err in errors:
        print(err, file=sys.stderr)
    if not args.dry_run:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=1))
    # Fail the run (GitHub emails the owner) only when the river data could not be read.
    return 1 if any(e.startswith(("river:", "telegram")) for e in errors) else 0


if __name__ == "__main__":
    sys.exit(main())
