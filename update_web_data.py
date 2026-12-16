import json
import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import requests

TZ_GR = ZoneInfo("Europe/Athens")
OUT_FILE = "data/prices.json"

def fetch_energy_charts(start_date: str, end_date: str):
    url = f"https://api.energy-charts.info/price?bzn=GR&start={start_date}T00:00Z&end={end_date}T23:59Z"
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
    r = requests.get(url, headers=headers, timeout=30)
    r.raise_for_status()
    data = r.json()
    unix_sec = data.get("unix_seconds", [])
    prices = data.get("price", [])

    days_map = {}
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
    start_fetch = prev_month_last.replace(day=1).strftime("%Y-%m-%d")
    end_fetch = (now_gr + timedelta(days=2)).strftime("%Y-%m-%d")

    fetched = fetch_energy_charts(start_fetch, end_fetch)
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
    print(f"Saved {len(existing_days)} days to {OUT_FILE}")

if __name__ == "__main__":
    main()
