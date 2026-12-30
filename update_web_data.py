# ... existing code ...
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
# ... existing code ...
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
