#!/usr/bin/env python3
import os, io, re, time, datetime as dt
import xml.etree.ElementTree as ET
from urllib.parse import urljoin
import urllib3
import requests
import pandas as pd
import smtplib
from email.message import EmailMessage
from zoneinfo import ZoneInfo

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ===== ΡΥΘΜΙΣΕΙΣ =====
TZ_GR = ZoneInfo("Europe/Athens")

# Ώρες λειτουργίας πάρκου σε ώρα Ελλάδας (06:00 έως 20:59)
PARK_START_HOUR = 6
PARK_END_HOUR   = 20

RETRY_EVERY_SEC = 10 * 60
CUTOFF_TIME_GR  = dt.time(20, 0)

RSS_URL         = "https://www.enexgroup.gr/el/web/guest/markets-publications-el-day-ahead-market/-/asset_publisher/6eBaUXF5VIb7/rss"
LEGACY_BASE_URL = "https://www.enexgroup.gr/documents/20126/200106/{d}_EL-DAM_Results_EN_v{ver:02d}.xlsx"
BACKUP_API_URL  = "https://api.energy-charts.info/price"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "el-GR,el;q=0.9,en-US;q=0.8,en;q=0.7",
}

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587
SMTP_USER = os.getenv("SMTP_USER")
SMTP_PASS = os.getenv("SMTP_PASS")
MAIL_TO   = os.getenv("MAIL_TO")


def send_mail(subject: str, body: str):
    if not (SMTP_USER and SMTP_PASS and MAIL_TO):
        raise RuntimeError("Λείπουν τα Secrets (SMTP_USER/SMTP_PASS/MAIL_TO)")
    msg = EmailMessage()
    msg["From"] = SMTP_USER
    msg["To"] = MAIL_TO
    msg["Subject"] = subject
    msg.set_content(body)
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as s:
        s.starttls()
        s.login(SMTP_USER, SMTP_PASS)
        s.send_message(msg)


def try_download_enex_xlsx(yyyymmdd: str) -> bytes | None:
    """Προσπαθεί να κατεβάσει το επίσημο Excel του EnEx Group (RSS + Legacy URL)."""
    file_regex = re.compile(rf"{yyyymmdd}_EL-DAM_Results_EN_v(\d+)", re.IGNORECASE)

    # 1. Έλεγχος μέσω RSS Feed
    try:
        r = requests.get(RSS_URL, headers=HEADERS, timeout=30, verify=False)
        print(f"[DEBUG] EnEx RSS status: {r.status_code}", flush=True)
        if r.status_code == 200 and r.content:
            root = ET.fromstring(r.content)
            candidates = []
            for item in root.findall(".//item"):
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                m = file_regex.search(title) or file_regex.search(link)
                if m and link:
                    candidates.append((int(m.group(1)), link))

            if candidates:
                candidates.sort(key=lambda x: x[0], reverse=True)
                for _, link in candidates:
                    full_url = urljoin("https://www.enexgroup.gr", link.replace("&amp;", "&"))
                    dl = requests.get(full_url, headers=HEADERS, timeout=30, verify=False)
                    if dl.status_code == 200 and len(dl.content) > 2000:
                        return dl.content
    except Exception as e:
        print(f"[DEBUG] EnEx RSS error: {e}", flush=True)

    # 2. Fallback στο παλιό σταθερό URL
    for ver in range(5, 0, -1):
        url = LEGACY_BASE_URL.format(d=yyyymmdd, ver=ver)
        try:
            r = requests.get(url, headers=HEADERS, timeout=20, verify=False)
            if r.status_code == 200 and len(r.content) > 2000:
                return r.content
        except Exception:
            pass

    return None


def process_enex_xlsx(xlsx_bytes: bytes, delivery_date: dt.date) -> pd.DataFrame | None:
    """Επεξεργάζεται το επίσημο Excel του EnEx Group και επιστρέφει DataFrame [ATHENS_TIME, MCP, SLOT_HOURS]."""
    df = pd.read_excel(io.BytesIO(xlsx_bytes))

    if "BIDDING_ZONE" in df.columns:
        df = df[df["BIDDING_ZONE"].astype(str).str.upper() == "GR"].copy()
    elif "BIDDING_ZONE_DESCR" in df.columns:
        df = df[df["BIDDING_ZONE_DESCR"].astype(str).str.upper().str.contains("GR|GREECE", na=False)].copy()

    df["MCP"] = pd.to_numeric(df["MCP"], errors="coerce")
    df["DELIVERY_MTU"] = pd.to_datetime(df["DELIVERY_MTU"], errors="coerce")
    df["DDAY"] = pd.to_datetime(df["DDAY"].astype(str), format="%Y%m%d", errors="coerce").dt.date

    df = df[df["DDAY"] == delivery_date].copy()
    if df.empty:
        return None

    df = df.groupby("DELIVERY_MTU", as_index=False)["MCP"].min()
    df["ATHENS_TIME"] = df["DELIVERY_MTU"] + dt.timedelta(hours=1)
    df["HOUR_GR"] = df["ATHENS_TIME"].dt.hour
    df = df[(df["HOUR_GR"] >= PARK_START_HOUR) & (df["HOUR_GR"] <= PARK_END_HOUR)].copy()
    df["SLOT_HOURS"] = 0.25  # 15λεπτα
    return df[["ATHENS_TIME", "MCP", "SLOT_HOURS"]]


def fetch_backup_api(delivery_date: dt.date) -> pd.DataFrame | None:
    """Backup πηγή: ENTSO-E / Energy-Charts API για τη ζώνη GR με retries και μεγαλύτερο timeout."""
    date_str = delivery_date.strftime("%Y-%m-%d")
    params = {
        "bzn": "GR",
        "start": f"{date_str}T00:00Z",
        "end": f"{date_str}T23:59Z",
    }

    for attempt in range(1, 4):
        try:
            print(f"[DEBUG] Fetching Backup API for {date_str} (attempt {attempt}/3)...", flush=True)
            r = requests.get(BACKUP_API_URL, params=params, headers=HEADERS, timeout=(15, 60))
            print(f"[DEBUG] Backup API status: {r.status_code}", flush=True)
            if r.status_code != 200:
                time.sleep(10)
                continue

            data = r.json()
            unix_seconds = data.get("unix_seconds") or []
            prices = data.get("price") or []

            if not unix_seconds or not prices:
                return None

            rows = []
            for ts, price in zip(unix_seconds, prices):
                if price is None:
                    continue
                dt_athens = dt.datetime.fromtimestamp(ts, tz=TZ_GR)
                if dt_athens.date() == delivery_date:
                    rows.append({
                        "ATHENS_TIME": dt_athens.replace(tzinfo=None),
                        "MCP": float(price),
                    })

            if not rows:
                return None

            df = pd.DataFrame(rows).sort_values("ATHENS_TIME").reset_index(drop=True)

            if len(df) >= 2:
                diff_mins = (df["ATHENS_TIME"].iloc[1] - df["ATHENS_TIME"].iloc[0]).total_seconds() / 60.0
                slot_hours = diff_mins / 60.0 if diff_mins > 0 else 1.0
            else:
                slot_hours = 1.0

            df["SLOT_HOURS"] = slot_hours
            df["HOUR_GR"] = df["ATHENS_TIME"].dt.hour
            df = df[(df["HOUR_GR"] >= PARK_START_HOUR) & (df["HOUR_GR"] <= PARK_END_HOUR)].copy()

            return df[["ATHENS_TIME", "MCP", "SLOT_HOURS"]] if not df.empty else None
        except Exception as e:
            print(f"[DEBUG] Backup API error (attempt {attempt}/3): {e}", flush=True)
            if attempt < 3:
                time.sleep(15 * attempt)

    return None


def build_and_send_report(df: pd.DataFrame, delivery_date: dt.date, source_label: str):
    min_row = df.loc[df["MCP"].idxmin()]
    max_row = df.loc[df["MCP"].idxmax()]
    avg_price = df["MCP"].mean()

    negatives = df[df["MCP"] < 0].sort_values("ATHENS_TIME")
    zeros = df[df["MCP"] == 0].sort_values("ATHENS_TIME")

    neg_hours = negatives["SLOT_HOURS"].sum() if not negatives.empty else 0.0
    zero_hours = zeros["SLOT_HOURS"].sum() if not zeros.empty else 0.0

    if negatives.empty and zeros.empty:
        header_summary = "ΣΥΝΟΨΗ: Καμία αρνητική και καμία μηδενική τιμή."
    else:
        header_summary = f"ΣΥΝΟΨΗ: {neg_hours:.2f} ώρες αρνητικές και {zero_hours:.2f} ώρες μηδενικές."

    subject = f"EnEx Group DAM {delivery_date} – {header_summary}"

    body = f"{header_summary}\n"
    body += f"Ημερομηνία: {delivery_date} | Διάστημα: 06:00 - 21:00 (Ώρα Ελλάδας)\n"
    body += f"Πηγή δεδομένων: {source_label}\n\n"

    if not negatives.empty:
        body += "--- ΑΡΝΗΤΙΚΕΣ ΤΙΜΕΣ ---\n"
        for r in negatives.itertuples():
            body += f"{r.ATHENS_TIME.strftime('%H:%M')} | Τιμή: {r.MCP / 1000.0:.4f} €/kWh\n"
        body += "\n"

    if not zeros.empty:
        body += "--- ΜΗΔΕΝΙΚΕΣ ΤΙΜΕΣ ---\n"
        for r in zeros.itertuples():
            body += f"{r.ATHENS_TIME.strftime('%H:%M')} | Τιμή: 0.0000 €/kWh\n"
        body += "\n"

    body += "--- ΣΤΑΤΙΣΤΙΚΑ ΗΜΕΡΑΣ ---\n"
    body += f"• Χαμηλότερη τιμή: {min_row['MCP'] / 1000.0:.4f} €/kWh (στις {min_row['ATHENS_TIME'].strftime('%H:%M')})\n"
    body += f"• Υψηλότερη τιμή:  {max_row['MCP'] / 1000.0:.4f} €/kWh (στις {max_row['ATHENS_TIME'].strftime('%H:%M')})\n"
    body += f"• Μέση τιμή ημέρας: {avg_price / 1000.0:.4f} €/kWh\n"

    send_mail(subject, body)
    print(f"[DEBUG] Email sent successfully using source: {source_label}", flush=True)


def main():
    now_gr = dt.datetime.now(TZ_GR)
    tomorrow = now_gr.date() + dt.timedelta(days=1)
    yyyymmdd = tomorrow.strftime("%Y%m%d")
    cutoff_dt = dt.datetime.combine(now_gr.date(), CUTOFF_TIME_GR, tzinfo=TZ_GR)
    print(f"[DEBUG] Looking for delivery date: {tomorrow} ({yyyymmdd})", flush=True)

    while True:
        # 1. Προσπάθεια από EnEx Group
        xlsx = try_download_enex_xlsx(yyyymmdd)
        if xlsx is not None:
            df = process_enex_xlsx(xlsx, tomorrow)
            if df is not None and not df.empty:
                build_and_send_report(df, tomorrow, "EnEx Group (Επίσημο Αρχείο)")
                return

        # 2. Αυτόματο Backup από ENTSO-E / Energy-Charts
        backup_df = fetch_backup_api(tomorrow)
        if backup_df is not None and not backup_df.empty:
            build_and_send_report(backup_df, tomorrow, "ENTSO-E / Energy-Charts (Backup)")
            return

        if dt.datetime.now(TZ_GR) >= cutoff_dt:
            print("[DEBUG] Cutoff reached, exiting.", flush=True)
            return

        print(f"[DEBUG] Data not published yet, sleeping {RETRY_EVERY_SEC}s...", flush=True)
        time.sleep(RETRY_EVERY_SEC)


if __name__ == "__main__":
    main()
