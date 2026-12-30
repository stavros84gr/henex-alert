import io
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import requests

TZ_GR = ZoneInfo("Europe/Athens")
OUT_FILE = "data/prices.json"


def _excel_serial_to_dt_gr(val: float) -> datetime:
    """Μετατρέπει Excel serial date (CET/EET από EnEx) σε datetime Ελλάδας."""
    base = datetime(1899, 12, 30, tzinfo=timezone.utc)
    dt_utc = base + timedelta(days=val)
    # Το EnEx δίνει ώρες CET (UTC+1) -> +1 ώρα για ώρα Ελλάδας (EET)
    return (dt_utc + timedelta(hours=1)).replace(tzinfo=TZ_GR)


def _parse_enex_xlsx(xlsx_bytes: bytes, target_yyyymmdd: str):
    """Διαβάζει το επίσημο XLSX του EnEx Group χωρίς εξωτερικές βιβλιοθήκες."""
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as zf:
        if "xl/worksheets/sheet1.xml" not in zf.namelist():
            return []

        shared_strings = []
        if "xl/sharedStrings.xml" in zf.namelist():
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
            for si in ss_root.findall(".//s:si", ns):
                texts = [t.text or "" for t in si.findall(".//s:t", ns)]
                shared_strings.append("".join(texts))

        sheet_root = ET.fromstring(zf.read("xl/worksheets/sheet1.xml"))
        ns = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}

        rows = []
        for row_el in sheet_root.findall(".//s:sheetData/s:row", ns):
            cells = {}
            for c_el in row_el.findall("s:c", ns):
                ref = c_el.attrib.get("r", "")
                col_match = re.match(r"([A-Z]+)", ref)
                if not col_match:
                    continue
                col = col_match.group(1)
                c_type = c_el.attrib.get("t", "")
                v_el = c_el.find("s:v", ns)
                if v_el is None or v_el.text is None:
                    continue
                val = v_el.text
                if c_type == "s":
                    idx = int(val)
                    val = shared_strings[idx] if 0 <= idx < len(shared_strings) else ""
                cells[col] = val
            if cells:
                rows.append(cells)

    if len(rows) < 2:
        return []

    header = rows[0]
    col_zone = col_mtu = col_mcp = col_dday = None
    for col, name in header.items():
        u = str(name).upper().strip()
        if u in ("BIDDING_ZONE", "BIDDING_ZONE_DESCR"):
            col_zone = col
        elif u == "DELIVERY_MTU":
            col_mtu = col
        elif u == "MCP":
            col_mcp = col
        elif u == "DDAY":
            col_dday = col

    if not col_mtu or not col_mcp:
        return []

    grouped = {}
    for r in rows[1:]:
        if col_zone and col_zone in r:
            z = str(r[col_zone]).upper()
            if "GR" not in z and "GREECE" not in z:
                continue
        if col_dday and col_dday in r and str(r[col_dday]).strip() != target_yyyymmdd:
            continue

        try:
            mcp = float(r[col_mcp])
        except (KeyError, ValueError):
            continue

        mtu_raw = r.get(col_mtu, "")
        if not mtu_raw:
            continue

        try:
            dt_gr = _excel_serial_to_dt_gr(float(mtu_raw))
        except ValueError:
            try:
                parsed = datetime.fromisoformat(str(mtu_raw).replace(" ", "T"))
                dt_gr = (parsed + timedelta(hours=1)).replace(tzinfo=TZ_GR)
            except Exception:
                continue

        d_str = dt_gr.strftime("%Y-%m-%d")
        t_str = dt_gr.strftime("%H:%M")
        key = f"{d_str} {t_str}"
        if key not in grouped or mcp < grouped[key]["mcp_mwh"]:
            grouped[key] = {
                "timestamp": int(dt_gr.timestamp()),
                "date": d_str,
                "time": t_str,
                "hour": dt_gr.hour,
                "mcp_mwh": round(mcp, 2),
                "mcp_kwh": round(mcp / 1000.0, 5),
                "is_park_hours": 6 <= dt_gr.hour <= 20,
            }

    slots = sorted(grouped.values(), key=lambda x: x["timestamp"])
    return slots


def fetch_enex_day(target_date: str):
    """Κατεβάζει τα επίσημα αποτελέσματα ημέρας από το EnEx Group (RSS ή direct URL)."""
    yyyymmdd = target_date.replace("-", "")
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "el-GR,el;q=0.9,en;q=0.8",
        "Referer": "https://www.enexgroup.gr/",
        "Cache-Control": "no-cache",
    }

    xlsx_bytes = None

    # 1. Προσπάθεια μέσω RSS feed του EnEx Group
    try:
        rss_url = "https://www.enexgroup.gr/el/web/guest/markets-publications-el-day-ahead-market/-/asset_publisher/6eBaUXF5VIb7/rss"
        r = requests.get(rss_url, headers=headers, timeout=(10, 20))
        print(f"[EnEx RSS {target_date}] HTTP {r.status_code}, len={len(r.text)}")
        if r.ok:
            pattern = rf'(?:href="|<link>)([^"<]*{yyyymmdd}_EL-DAM_Results_EN_v(\d+)[^"<]*)'
            matches = re.findall(pattern, r.text, flags=re.IGNORECASE)
            print(f"[EnEx RSS {target_date}] Matches found: {len(matches)}")
            candidates = sorted(
                [(int(ver), link.replace("&amp;", "&")) for link, ver in matches],
                key=lambda x: x[0],
                reverse=True,
            )
            for _, link in candidates:
                full_url = link if link.startswith("http") else f"https://www.enexgroup.gr{link}"
                fr = requests.get(full_url, headers=headers, timeout=(10, 25))
                print(f"[EnEx XLSX {target_date}] HTTP {fr.status_code}, bytes={len(fr.content)}")
                if fr.ok and len(fr.content) > 2000:
                    xlsx_bytes = fr.content
                    break
    except Exception as e:
        print(f"[EnEx RSS {target_date}] Error: {e}")

    # 2. Fallback σε direct documents URL
    if not xlsx_bytes:
        for ver in (3, 2, 1):
            legacy_url = f"https://www.enexgroup.gr/documents/20126/200106/{yyyymmdd}_EL-DAM_Results_EN_v{ver:02d}.xlsx"
            try:
                fr = requests.get(legacy_url, headers=headers, timeout=(10, 20))
                if fr.ok and len(fr.content) > 2000:
                    print(f"[EnEx Direct {target_date}] OK v{ver:02d} ({len(fr.content)} bytes)")
                    xlsx_bytes = fr.content
                    break
            except Exception as e:
                print(f"[EnEx Direct {target_date}] v{ver:02d} err: {e}")
                continue

    if not xlsx_bytes:
        return []

    return _parse_enex_xlsx(xlsx_bytes, yyyymmdd)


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
    updated_count = 0

    # 1. ΠΡΩΤΗ ΠΗΓΗ: Επίσημο EnEx Group για τις τελευταίες 4 ημέρες + αύριο
    for offset in range(-3, 2):
        d_str = (now_gr + timedelta(days=offset)).strftime("%Y-%m-%d")
        try:
            slots = fetch_enex_day(d_str)
            if slots:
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
                print(f"[EnEx OK] {d_str}: {len(slots)} slots")
        except Exception as e:
            print(f"[EnEx Skip] {d_str}: {e}")

    # 2. ΔΕΥΤΕΡΗ ΠΗΓΗ (FALLBACK): Energy-Charts αν λείπει ακόμα η σημερινή ή η αυριανή ή δεν πήραμε τίποτα από EnEx
    today_str = now_gr.strftime("%Y-%m-%d")
    tomorrow_str = (now_gr + timedelta(days=1)).strftime("%Y-%m-%d")
    if updated_count == 0 or today_str not in existing_days or (now_gr.hour >= 14 and tomorrow_str not in existing_days):
        if len(existing_days) >= 15:
            start_fetch = (now_gr - timedelta(days=5)).strftime("%Y-%m-%d")
        else:
            first_of_this_month = now_gr.replace(day=1)
            prev_month_last = first_of_this_month - timedelta(days=1)
            start_fetch = prev_month_last.replace(day=1).strftime("%Y-%m-%d")

        end_fetch = (now_gr + timedelta(days=2)).strftime("%Y-%m-%d")
        try:
            fetched = fetch_energy_charts_with_retry(start_fetch, end_fetch, retries=2)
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
        except Exception as e:
            print(f"WARNING: Could not reach Energy-Charts fallback ({e}).")

    if updated_count == 0:
        print(f"WARNING: No new data fetched from EnEx or Energy-Charts. Keeping existing {OUT_FILE}.")
        sys.exit(0)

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
