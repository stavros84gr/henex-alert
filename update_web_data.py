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

TZ_GR = ZoneInfo("Europe/Athens")
OUT_FILE = "data/prices.json"
# ... existing code ...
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
# ... existing code ...
