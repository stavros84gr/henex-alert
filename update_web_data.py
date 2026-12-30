import io
import json
import os
import re
import time
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import requests

try:
    from curl_cffi import requests as cffi_requests
    HAS_CFFI = True
except ImportError:
    cffi_requests = None
    HAS_CFFI = False

TZ_GR = ZoneInfo("Europe/Athens")
OUT_FILE = "data/prices.json"


def _col_to_idx(col_ref: str) -> int:
    """Μετατρέπει αναφορά στήλης Excel (π.χ. 'A1', 'AB12') σε 0-based index."""
    col = "".join(ch for ch in col_ref if ch.isalpha()).upper()
    idx = 0
    for ch in col:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _parse_enex_xlsx(xlsx_bytes: bytes, yyyymmdd: str):
    """Διαβάζει τα 15λεπτα/ωριαία αποτελέσματα από το επίσημο XLSX του EnEx Group."""
    try:
        with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as zf:
            shared_strings = []
            if "xl/sharedStrings.xml" in zf.namelist():
                ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in ss_root.iter():
                    if si.tag.endswith("}si"):
                        texts = [t.text or "" for t in si.iter() if t.tag.endswith("}t")]
                        shared_strings.append("".join(texts))

            sheet_name = next(
                (n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")),
                None,
            )
            if not sheet_name:
                return []

            ws_root = ET.fromstring(zf.read(sheet_name))
            rows = []
            for row_el in ws_root.iter():
                if not row_el.tag.endswith("}row"):
                    continue
                row_vals = {}
                for c_el in row_el:
                    if not c_el.tag.endswith("}c"):
                        continue
                    ref = c_el.attrib.get("r", "")
                    if not ref:
                        continue
                    c_idx = _col_to_idx(ref)
                    c_type = c_el.attrib.get("t", "")
                    v_el = next((ch for ch in c_el if ch.tag.endswith("}v")), None)
                    val = v_el.text if v_el is not None else ""
                    if c_type == "s" and val.isdigit():
                        s_i = int(val)
                        val = shared_strings[s_i] if s_i < len(shared_strings) else ""
                    elif c_type == "inlineStr":
                        val = "".join(t.text or "" for t in c_el.iter() if t.tag.endswith("}t"))
                    row_vals[c_idx] = str(val).strip()
                if row_vals:
                    rows.append(row_vals)
    except Exception as e:
        print(f"[EnEx XLSX Parse Error {yyyymmdd}]: {e}")
        return []

    # Εύρεση στηλών ώρας (MTU/Delivery/Hour) και τιμής (MCP / Price)
    header_idx = None
    col_mcp = None
    col_mtu = None
    for i, r in enumerate(rows[:25]):
        joined = " ".join(r.values()).upper()
        if "MCP" in joined and ("DELIVERY" in joined or "MTU" in joined or "HOUR" in joined or "TIME" in joined or "PERIOD" in joined):
            header_idx = i
            for ci, txt in r.items():
                tu = txt.upper()
                if col_mcp is None and "MCP" in tu:
                    col_mcp = ci
                if col_mtu is None and any(k in tu for k in ("DELIVERY", "MTU", "HOUR", "TIME", "PERIOD")):
                    col_mtu = ci
            break

    if header_idx is None or col_mcp is None:
        return []

    slots = []
    target_dt = datetime.strptime(yyyymmdd, "%Y%m%d").replace(tzinfo=TZ_GR)
    for r in rows[header_idx + 1:]:
        raw_price = r.get(col_mcp, "").replace(",", ".")
        if not raw_price:
            continue
        try:
            mcp_mwh = float(raw_price)
        except ValueError:
            continue

        raw_time = r.get(col_mtu, "") if col_mtu is not None else ""
        # Υποστήριξη μορφών: '00:00', '00:15', '2026-12-30 00:00', ή αριθμού περιόδου
        m_hm = re.search(r"(\d{1,2}):(\d{2})", raw_time)
        if m_hm:
            h_num = int(m_hm.group(1))
            min_num = int(m_hm.group(2))
            if h_num >= 24:
                continue
        else:
            continue

        dt_local = target_dt.replace(hour=h_num, minute=min_num, second=0, microsecond=0)
        ts = int(dt_local.timestamp())
        t_str = f"{h_num:02d}:{min_num:02d}"
        slots.append({
            "timestamp": ts,
            "time": t_str,
            "hour": h_num,
            "mcp_mwh": round(mcp_mwh, 2),
            "mcp_kwh": round(mcp_mwh / 1000.0, 5),
            "is_park_hours": 6 <= h_num <= 20,
        })

    # Αφαίρεση τυχόν διπλοεγγραφών και ταξινόμηση
    by_time = {s["time"]: s for s in slots}
    return sorted(by_time.values(), key=lambda x: x["timestamp"])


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

    def _get(url: str, timeout_val: int = 25):
        if HAS_CFFI:
            return cffi_requests.get(url, headers=headers, impersonate="chrome", timeout=timeout_val)
        return requests.get(url, headers=headers, timeout=(10, timeout_val))

    xlsx_bytes = None

    # 1. Προσπάθεια μέσω RSS feed του EnEx Group
    try:
        rss_url = "https://www.enexgroup.gr/el/web/guest/markets-publications-el-day-ahead-market/-/asset_publisher/6eBaUXF5VIb7/rss"
        r = _get(rss_url, 20)
        print(f"[EnEx RSS {target_date}] HTTP {r.status_code}, len={len(r.text)} (cffi={HAS_CFFI})")
        if r.status_code == 200:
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
                fr = _get(full_url, 25)
                print(f"[EnEx XLSX {target_date}] HTTP {fr.status_code}, bytes={len(fr.content)}")
                if fr.status_code == 200 and len(fr.content) > 2000:
                    xlsx_bytes = fr.content
                    break
    except Exception as e:
        print(f"[EnEx RSS {target_date}] Error: {e}")

    # 2. Fallback σε direct documents URL
    if not xlsx_bytes:
        for ver in (3, 2, 1):
            legacy_url = f"https://www.enexgroup.gr/documents/20126/200106/{yyyymmdd}_EL-DAM_Results_EN_v{ver:02d}.xlsx"
            try:
                fr = _get(legacy_url, 20)
                if fr.status_code == 200 and len(fr.content) > 2000:
                    print(f"[EnEx Direct {target_date}] OK v{ver:02d} ({len(fr.content)} bytes)")
                    xlsx_bytes = fr.content
                    break
            except Exception as e:
                print(f"[EnEx Direct {target_date}] v{ver:02d} err: {e}")
                continue

    if not xlsx_bytes:
        return []

    return _parse_enex_xlsx(xlsx_bytes, yyyymmdd)


def fetch_energy_charts_range(start_str: str, end_str: str):
    """Fallback από Energy-Charts API (GR bidding zone)."""
    url = f"https://api.energy-charts.info/price?bzn=GR&start={start_str}T00:00Z&end={end_str}T23:59Z"
    headers = {"User-Agent": "Mozilla/5.0 (compatible; EnExDAMMonitor/1.0)"}

    last_err = None
    for attempt in range(1, 3):
        try:
            print(f"[Energy-Charts Attempt {attempt}/2] Fetching {start_str} -> {end_str} ...")
            r = requests.get(url, headers=headers, timeout=(10, 20))
            r.raise_for_status()
            data = r.json()
            unix_seconds = data.get("unix_seconds", [])
            prices = data.get("price", [])

            by_day = {}
            for ts, p in zip(unix_seconds, prices):
                if p is None:
                    continue
                dt = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(TZ_GR)
                d_str = dt.strftime("%Y-%m-%d")
                t_str = dt.strftime("%H:%M")
                by_day.setdefault(d_str, []).append({
                    "timestamp": int(ts),
                    "time": t_str,
                    "hour": dt.hour,
                    "mcp_mwh": round(float(p), 2),
                    "mcp_kwh": round(float(p) / 1000.0, 5),
                    "is_park_hours": 6 <= dt.hour <= 20,
                })
            return by_day
        except Exception as e:
            last_err = e
            print(f"[Energy-Charts Attempt {attempt}] Failed: {e}")
            if attempt < 2:
                time.sleep(2)

    print(f"WARNING: Could not reach Energy-Charts fallback ({last_err}).")
    return {}


def main():
    os.makedirs(os.path.dirname(OUT_FILE), exist_ok=True)
    store = {"updated_at": "", "source": "EnEx / ENTSO-E (Verified JSON)", "days": {}}

    if os.path.exists(OUT_FILE):
        try:
            with open(OUT_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict) and isinstance(loaded.get("days"), dict):
                    store = loaded
        except Exception as e:
            print(f"WARNING: Could not read existing {OUT_FILE}: {e}")

    now_gr = datetime.now(TZ_GR)
    updated_count = 0

    # 1. Έλεγχος τελευταίων 4 ημερών + αύριο μέσω EnEx Group (curl_cffi)
    target_dates = [
        (now_gr + timedelta(days=offset)).strftime("%Y-%m-%d")
        for offset in (-3, -2, -1, 0, 1)
    ]

    for d_str in target_dates:
        slots = fetch_enex_day(d_str)
        if slots:
            slot_hours = 0.25 if len(slots) >= 48 else 1.0
            store["days"][d_str] = {
                "date": d_str,
                "slot_hours": slot_hours,
                "slots": slots,
            }
            updated_count += 1
            print(f"[EnEx] Updated {d_str}: {len(slots)} slots ({slot_hours}h)")

    # 2. Fallback σε Energy-Charts αν λείπει η σημερινή ή αυριανή ημέρα
    today_str = now_gr.strftime("%Y-%m-%d")
    tomorrow_str = (now_gr + timedelta(days=1)).strftime("%Y-%m-%d")
    if today_str not in store["days"] or tomorrow_str not in store["days"]:
        ec_start = (now_gr - timedelta(days=5)).strftime("%Y-%m-%d")
        ec_end = (now_gr + timedelta(days=2)).strftime("%Y-%m-%d")
        ec_days = fetch_energy_charts_range(ec_start, ec_end)
        for d_str, slots in ec_days.items():
            if slots:
                slot_hours = 0.25 if len(slots) >= 48 else 1.0
                store["days"][d_str] = {
                    "date": d_str,
                    "slot_hours": slot_hours,
                    "slots": slots,
                }
                updated_count += 1
                print(f"[Energy-Charts] Updated {d_str}: {len(slots)} slots ({slot_hours}h)")

    if updated_count > 0:
        store["updated_at"] = now_gr.strftime("%Y-%m-%d %H:%M:%S")
        with open(OUT_FILE, "w", encoding="utf-8") as f:
            json.dump(store, f, ensure_ascii=False)
        print(f"SUCCESS: Saved {len(store['days'])} total days ({updated_count} updated) to {OUT_FILE}")
    else:
        print(f"WARNING: No new data fetched from EnEx or Energy-Charts. Keeping existing {OUT_FILE}.")


if __name__ == "__main__":
    main()
