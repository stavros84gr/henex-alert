import json
import os
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import requests

TZ_GR = ZoneInfo("Europe/Athens")
OUT_FILE = "data/prices.json"


def fetch_energy_charts_chunk(start_date: str, end_date: str, retries: int = 3):
    url = (
        f"https://api.energy-charts.info/price"
        f"?bzn=GR&start={start_date}T00:00Z&end={end_date}T23:59Z"
    )
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}

    for attempt in range(1, retries + 1):
        try:
            r = requests.get(url, headers=headers, timeout=(15, 60))
            r.raise_for_status()
            return r.json()
        except requests.exceptions.RequestException as e:
            print(
                f"[WARN] Energy-Charts ({start_date}..{end_date}) attempt {attempt}/{retries} failed: {e}",
                flush=True,
            )
            if attempt < retries:
                time.sleep(10 * attempt)
            else:
                raise


def fetch_energy_charts(start_dt: datetime, end_dt: datetime):
    days_map = {}
    cursor = start_dt

    # Σπάμε το διάστημα σε κομμάτια των 10 ημερών για να μη βαραίνει το API
    while cursor <= end_dt:
        chunk_end = min(cursor + timedelta(days=9), end_dt)
        s_str = cursor.strftime("%Y-%m-%d")
        e_str = chunk_end.strftime("%Y-%m-%d")

        data = fetch_energy_charts_chunk(s_str, e_str)
        unix_sec = data.get("unix_seconds", [])
        prices = data.get("price", [])

        for ts, p in zip(unix_sec, prices):
            if p is None:
                continue
            dt_gr = datetime.fromtimestamp(ts, tz=ZoneInfo("UTC")).astimezone(TZ_GR)
            d_str = dt_gr.strftime("%Y-%m-%d")
            t_str = dt_gr.strftime("%H:%M")
            h_num = dt_gr.hour
            days_map.setdefault(d_str, []).append({
                "timestamp": int(ts),
                "date": d_str,
                "time": t_str,
                "hour": h_num,
                "mcp_mwh": round(float(p), 2),
                "mcp_kwh": round(float(p) / 1000.0, 5),
                "is_park_hours": 6 <= h_num <= 20,
            })

        cursor = chunk_end + timedelta(days=1)

    # Αφαίρεση τυχόν διπλότυπων timestamps σε όρια ημερών
    for d_str, slots in days_map.items():
        unique = {s["timestamp"]: s for s in slots}
        days_map[d_str] = sorted(unique.values(), key=lambda x: x["timestamp"])

    return days_map


def main():
    os.makedirs("data", exist_ok=True)
    existing_days = {}
    if os.path.exists(OUT_FILE):
        try:
            with open(OUT_FILE, "r", encoding="utf-8") as f:
                old = json.load(f)
                existing_days = old.get("days", {})
        except Exception:
            existing_days = {}

    now_gr = datetime.now(TZ_GR)
    # Φέρνουμε από την 1η του προηγούμενου μήνα έως +2 μέρες μπροστά
    first_of_this_month = now_gr.replace(day=1)
    prev_month_last = first_of_this_month - timedelta(days=1)
    start_dt = prev_month_last.replace(day=1)
    end_dt = now_gr + timedelta(days=2)

    fetched = fetch_energy_charts(start_dt, end_dt)
    for d_str, slots in fetched.items():
        if slots:
            slots.sort(key=lambda x: x["timestamp"])
            slot_hours = 1.0
            if len(slots) >= 2:
                diff = slots[1]["timestamp"] - slots[0]["timestamp"]
                if diff > 0:
                    slot_hours = round(diff / 3600.0, 4)
            existing_days[d_str] = {
                "date": d_str,
                "slot_hours": slot_hours,
                "slots": slots,
            }

    payload = {
        "updated_at": now_gr.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "source": "EnEx / ENTSO-E (Verified JSON)",
        "days": dict(sorted(existing_days.items())),
    }

    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    print(f"Saved {len(existing_days)} days to {OUT_FILE}", flush=True)


if __name__ == "__main__":
    main()
