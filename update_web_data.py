import os
import json
import re
import io
import zipfile
import time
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

try:
    from playwright.sync_api import sync_playwright
    HAS_PLAYWRIGHT = True
except ImportError:
    HAS_PLAYWRIGHT = False

TZ_GR = ZoneInfo("Europe/Athens")
OUT_FILE = "data/prices.json"


def _parse_enex_xlsx(xlsx_bytes: bytes, yyyymmdd: str):
    """Διαβάζει ένα επίσημο XLSX αρχείο αποτελεσμάτων του EnEx Group χωρίς pandas/openpyxl."""
    try:
        with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as zf:
            # 1. Shared strings (αν υπάρχουν)
            shared_strings = []
            if "xl/sharedStrings.xml" in zf.namelist():
                root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in root.iter():
                    if si.tag.endswith("}si") or si.tag == "si":
                        texts = [t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"]
                        shared_strings.append("".join(texts))

            # 2. Εύρεση πρώτου sheet
            sheet_name = None
            for name in sorted(zf.namelist()):
                if name.startswith("xl/worksheets/sheet") and name.endswith(".xml"):
                    sheet_name = name
                    break
            if not sheet_name:
                return []

            sheet_root = ET.fromstring(zf.read(sheet_name))
            rows = []
            for row_el in sheet_root.iter():
                if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                    continue
                row_vals = []
                for c_el in row_el:
                    if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                        continue
                    c_type = c_el.attrib.get("t", "")
                    val_text = None
                    for child in c_el:
                        if child.tag.endswith("}v") or child.tag == "v":
                            val_text = child.text
                            break
                        if child.tag.endswith("}is") or child.tag == "is":
                            texts = [t.text or "" for t in child.iter() if t.tag.endswith("}t") or t.tag == "t"]
                            val_text = "".join(texts)
                            break
                    if val_text is None:
                        row_vals.append("")
                    elif c_type == "s":
                        idx = int(val_text)
                        row_vals.append(shared_strings[idx] if 0 <= idx < len(shared_strings) else "")
                    else:
                        row_vals.append(val_text)
                if any(str(v).strip() for v in row_vals):
                    rows.append(row_vals)

            if not rows:
                return []

            # 3. Εύρεση στήλης MCP (τιμής)
            header_idx = -1
            mcp_col = -1
            for i, r in enumerate(rows[:15]):
                upper = [str(c).upper().strip() for c in r]
                for j, col_name in enumerate(upper):
                    if col_name == "MCP" or "MCP (" in col_name or "CLEARING PRICE" in col_name:
                        header_idx = i
                        mcp_col = j
                        break
                if mcp_col != -1:
                    break

            if header_idx == -1 or mcp_col == -1:
                return []

            # 4. Εξαγωγή τιμών για κάθε slot
            prices = []
            for r in rows[header_idx + 1 :]:
                if mcp_col >= len(r):
                    continue
                raw = str(r[mcp_col]).strip().replace(",", ".")
                if not raw:
                    continue
                try:
                    val = float(raw)
                    prices.append(round(val, 2))
                except ValueError:
                    continue

            if not prices:
                return []

            # Ανάλογα με το πλήθος (96 = 15λεπτα, 24 = ωριαία)
            count = len(prices)
            if count not in (23, 24, 25, 92, 96, 100):
                # Αν είναι πολλαπλάσιο (π.χ. αγορά + άλλη στήλη), κρατάμε τα πρώτα 96 ή 24
                if count > 96:
                    prices = prices[:96]
                    count = 96
                elif 24 < count < 92:
                    prices = prices[:24]
                    count = 24

            is_15min = count >= 48
            base_dt = datetime.strptime(yyyymmdd, "%Y%m%d").replace(tzinfo=TZ_GR)
            slots = []
            for idx, p in enumerate(prices):
                step_minutes = 15 if is_15min else 60
                dt = base_dt + timedelta(minutes=idx * step_minutes)
                t_str = dt.strftime("%H:%M")
                h_num = dt.hour
                slots.append({
                    "timestamp": int(dt.timestamp()),
                    "time": t_str,
                    "hour": h_num,
                    "mcp_mwh": round(p, 2),
                    "mcp_kwh": round(p / 1000.0, 5),
                    "is_park_hours": 6 <= h_num <= 20,
                })
            return slots
    except Exception as e:
        print(f"[XLSX Parse {yyyymmdd}] Error: {e}")
        return []


def fetch_enex_day(target_date: str):
    """Κατεβάζει τα επίσημα αποτελέσματα ημέρας από το EnEx Group (curl_cffi / requests)."""
    yyyymmdd = target_date.replace("-", "")
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "el-GR,el;q=0.9,en;q=0.8",
        "Referer": "https://www.enexgroup.gr/",
        "Cache-Control": "no-cache",
    }

    def _get(url: str, timeout_val: int = 20):
        if HAS_CFFI:
            return cffi_requests.get(url, headers=headers, impersonate="chrome", timeout=timeout_val)
        return requests.get(url, headers=headers, timeout=(10, timeout_val))

    xlsx_bytes = None

    # 1. Προσπάθεια μέσω RSS feed
    try:
        rss_url = "https://www.enexgroup.gr/el/web/guest/markets-publications-el-day-ahead-market/-/asset_publisher/6eBaUXF5VIb7/rss"
        r = _get(rss_url, 20)
        print(f"[EnEx RSS {target_date}] HTTP {r.status_code}, len={len(r.text)} (cffi={HAS_CFFI})")
        if r.status_code == 200:
            pattern = rf'(?:href="|<link>)([^"<]*{yyyymmdd}_EL-DAM_Results_EN_v(\d+)[^"<]*)'
            matches = re.findall(pattern, r.text, flags=re.IGNORECASE)
            candidates = sorted(
                [(int(ver), link.replace("&amp;", "&")) for link, ver in matches],
                key=lambda x: x[0],
                reverse=True,
            )
            for _, link in candidates:
                full_url = link if link.startswith("http") else f"https://www.enexgroup.gr{link}"
                fr = _get(full_url, 25)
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
                fr = _get(legacy_url, 15)
                if fr.status_code == 200 and len(fr.content) > 2000:
                    print(f"[EnEx Direct {target_date}] OK v{ver:02d} ({len(fr.content)} bytes)")
                    xlsx_bytes = fr.content
                    break
            except Exception:
                continue

    if not xlsx_bytes:
        return []

    return _parse_enex_xlsx(xlsx_bytes, yyyymmdd)


def fetch_enex_via_playwright(target_dates):
    """Χρησιμοποιεί πραγματικό headless Chromium για να περάσει το Cloudflare του EnEx Group."""
    if not HAS_PLAYWRIGHT:
        print("[Playwright] Not installed, skipping.")
        return {}

    results = {}
    rss_url = "https://www.enexgroup.gr/el/web/guest/markets-publications-el-day-ahead-market/-/asset_publisher/6eBaUXF5VIb7/rss"
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                locale="el-GR",
            )
            page = context.new_page()
            print(f"[Playwright] Loading EnEx RSS: {rss_url}")
            page.goto(rss_url, wait_until="networkidle", timeout=45000)
            rss_text = page.content()
            print(f"[Playwright] RSS loaded ({len(rss_text)} chars)")

            for target_date in target_dates:
                yyyymmdd = target_date.replace("-", "")
                pattern = rf'(?:href="|<link>)([^"<]*{yyyymmdd}_EL-DAM_Results_EN_v(\d+)[^"<]*)'
                matches = re.findall(pattern, rss_text, flags=re.IGNORECASE)
                candidates = sorted(
                    [(int(ver), link.replace("&amp;", "&")) for link, ver in matches],
                    key=lambda x: x[0],
                    reverse=True,
                )
                for _, link in candidates:
                    full_url = link if link.startswith("http") else f"https://www.enexgroup.gr{link}"
                    resp = context.request.get(full_url, timeout=30000)
                    body = resp.body()
                    print(f"[Playwright XLSX {target_date}] HTTP {resp.status}, bytes={len(body)}")
                    if resp.status == 200 and len(body) > 2000:
                        slots = _parse_enex_xlsx(body, yyyymmdd)
                        if slots:
                            results[target_date] = slots
                            break
            browser.close()
    except Exception as e:
        print(f"[Playwright] Error: {e}")

    return results


def fetch_energy_charts_range(start_date: str, end_date: str):
    """Fallback πηγή από Energy-Charts API."""
    url = f"https://api.energy-charts.info/price?bzn=GR&start={start_date}T00:00Z&end={end_date}T23:59Z"
    headers = {"User-Agent": "Mozilla/5.0"}
    last_err = None

    for attempt in range(1, 3):
        try:
            print(f"[Energy-Charts Attempt {attempt}/2] Fetching {start_date} -> {end_date} ...")
            r = requests.get(url, headers=headers, timeout=(10, 20))
            r.raise_for_status()
            data = r.json()
            unix_seconds = data.get("unix_seconds", [])
            prices = data.get("price", [])
            days = {}
            for ts, p in zip(unix_seconds, prices):
                if p is None:
                    continue
                dt = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(TZ_GR)
                d_str = dt.strftime("%Y-%m-%d")
                h_num = dt.hour
                days.setdefault(d_str, []).append({
                    "timestamp": int(ts),
                    "time": dt.strftime("%H:%M"),
                    "hour": h_num,
                    "mcp_mwh": round(float(p), 2),
                    "mcp_kwh": round(float(p) / 1000.0, 5),
                    "is_park_hours": 6 <= h_num <= 20,
                })
            return days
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

    target_dates = [
        (now_gr + timedelta(days=offset)).strftime("%Y-%m-%d")
        for offset in (-3, -2, -1, 0, 1)
    ]

    # 1. Προσπάθεια μέσω EnEx Group (curl_cffi)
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

    # 2. Αν λείπει η σημερινή ή αυριανή, δοκιμή με πραγματικό Chrome (Playwright)
    today_str = now_gr.strftime("%Y-%m-%d")
    tomorrow_str = (now_gr + timedelta(days=1)).strftime("%Y-%m-%d")
    missing_dates = [d for d in target_dates if d not in store["days"]]
    if today_str not in store["days"] or tomorrow_str not in store["days"]:
        pw_days = fetch_enex_via_playwright(missing_dates or target_dates)
        for d_str, slots in pw_days.items():
            if slots:
                slot_hours = 0.25 if len(slots) >= 48 else 1.0
                store["days"][d_str] = {
                    "date": d_str,
                    "slot_hours": slot_hours,
                    "slots": slots,
                }
                updated_count += 1
                print(f"[Playwright] Updated {d_str}: {len(slots)} slots ({slot_hours}h)")

    # 3. Fallback σε Energy-Charts αν ακόμα λείπει η σημερινή ή αυριανή ημέρα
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
        print(f"WARNING: No new data fetched from EnEx, Playwright or Energy-Charts. Keeping existing {OUT_FILE}.")


if __name__ == "__main__":
    main()
