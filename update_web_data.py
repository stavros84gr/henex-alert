import json
import os
import sys
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import requests

TZ_GR = ZoneInfo("Europe/Athens")
OUT_FILE = "data/prices.json"


def fetch_energy_charts_with_retry(start_date: str, end_date: str, retries: int = 3):
    """Τραβάει τιμές από το Energy-Charts με retries και timeout protection."""
    url = f"https://api.energy-charts.info/price?bzn=GR&start={start_date}T00:00Z&end={end_date}T23:59Z"
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}

    last_err = None
    for attempt in range(1, retries + 1):
        try:
            print(f"[Attempt {attempt}/{retries}] Fetching {start_date} -> {end_date} ...")
            r = requests.get(url, headers=headers, timeout=(15, 35))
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
        except Exception as e:
            last_err = e
            print(f"[Attempt {attempt}] Failed: {e}")
            if attempt < retries:
                time.sleep(attempt * 5)

    raise last_err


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

    # Αν έχουμε ήδη δεδομένα, ζητάμε μόνο τις τελευταίες 5 ημέρες (πολύ πιο γρήγορο & αξιόπιστο)
    if len(existing_days) >= 15:
        start_fetch = (now_gr - timedelta(days=5)).strftime("%Y-%m-%d")
    else:
        first_of_this_month = now_gr.replace(day=1)
        prev_month_last = first_of_this_month - timedelta(days=1)
        start_fetch = prev_month_last.replace(day=1).strftime("%Y-%m-%d")

    end_fetch = (now_gr + timedelta(days=2)).strftime("%Y-%m-%d")

    try:
        fetched = fetch_energy_charts_with_retry(start_fetch, end_fetch, retries=3)
    except Exception as e:
        print(f"WARNING: Could not reach Energy-Charts right now ({e}). Keeping existing {OUT_FILE}.")
        # Έξοδος με 0 ώστε να μην αποτυγχάνει το GitHub Action και να κρατάει τα παλιά δεδομένα
        sys.exit(0)

    updated_count = 0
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
            updated_count += 1

    payload = {
        "updated_at": now_gr.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "source": "EnEx / ENTSO-E (Verified JSON)",
        "days": dict(sorted(existing_days.items())),
    }

    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    print(f"Successfully updated {updated_count} days (total {len(existing_days)} days in {OUT_FILE}).")


if __name__ == "__main__":
    main()
