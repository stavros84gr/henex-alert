#!/usr/bin/env python3
import os, io, re, time, datetime as dt
import xml.etree.ElementTree as ET
from urllib.parse import urljoin
import pandas as pd
import smtplib
from email.message import EmailMessage
from zoneinfo import ZoneInfo
from playwright.sync_api import sync_playwright

# ===== ΡΥΘΜΙΣΕΙΣ =====
TZ_GR = ZoneInfo("Europe/Athens")

# Ώρες λειτουργίας πάρκου σε ώρα Ελλάδας (06:00 έως 20:59)
PARK_START_HOUR = 6
PARK_END_HOUR   = 20 

RETRY_EVERY_SEC = 10 * 60 
CUTOFF_TIME_GR  = dt.time(23, 59)

RSS_URL  = "https://www.enexgroup.gr/el/web/guest/markets-publications-el-day-ahead-market/-/asset_publisher/6eBaUXF5VIb7/rss"
PAGE_URL = "https://www.enexgroup.gr/el/web/guest/markets-publications-el-day-ahead-market"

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

def try_download_xlsx(yyyymmdd: str) -> bytes | None:
    file_regex = re.compile(rf"{yyyymmdd}_EL-DAM_Results_EN_v(\d+)", re.IGNORECASE)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=True,
                args=["--disable-blink-features=AutomationControlled"]
            )
            context = browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                locale="el-GR",
                accept_downloads=True
            )
            page = context.new_page()

            # 1. Επίσκεψη στην κύρια σελίδα ώστε να περάσει τυχόν έλεγχο ασφαλείας (Cloudflare/WAF)
            print(f"[DEBUG] Opening page in Chromium: {PAGE_URL}", flush=True)
            page.goto(PAGE_URL, wait_until="networkidle", timeout=60000)
            page.wait_for_timeout(3000)

            # 2. Αναζήτηση του αρχείου απευθείας στα links της σελίδας
            links = page.locator("a").all()
            candidates = []
            for link in links:
                try:
                    txt = (link.inner_text() or "").strip()
                    href = link.get_attribute("href") or ""
                    m = file_regex.search(txt) or file_regex.search(href)
                    if m and href:
                        candidates.append((int(m.group(1)), href, link))
                except Exception:
                    continue

            print(f"[DEBUG] Page matching candidates: {len(candidates)}", flush=True)

            if candidates:
                candidates.sort(key=lambda x: x[0], reverse=True)
                for ver, href, link_el in candidates:
                    full_url = urljoin("https://www.enexgroup.gr", href)
                    print(f"[DEBUG] Trying download v{ver:02d}: {full_url}", flush=True)
                    # Δοκιμή λήψης με τα cookies του browser
                    resp = context.request.get(full_url, timeout=60000)
                    print(f"[DEBUG] Browser request status: {resp.status}, len: {len(resp.body())}", flush=True)
                    if resp.status == 200 and len(resp.body()) > 2000:
                        browser.close()
                        return resp.body()

                    # Εναλλακτικά: πραγματικό click στο link για download
                    try:
                        with page.expect_download(timeout=30000) as download_info:
                            link_el.click()
                        download = download_info.value
                        path = download.path()
                        if path:
                            with open(path, "rb") as f:
                                data = f.read()
                            if len(data) > 2000:
                                browser.close()
                                return data
                    except Exception as e:
                        print(f"[DEBUG] Click download failed: {e}", flush=True)

            # 3. Fallback: Έλεγχος του RSS feed μέσα από τον ίδιο browser session
            print(f"[DEBUG] Checking RSS via browser session: {RSS_URL}", flush=True)
            rss_resp = context.request.get(RSS_URL, timeout=60000)
            print(f"[DEBUG] RSS status: {rss_resp.status}", flush=True)
            if rss_resp.status == 200:
                root = ET.fromstring(rss_resp.body())
                rss_candidates = []
                for item in root.findall(".//item"):
                    title = (item.findtext("title") or "").strip()
                    link = (item.findtext("link") or "").strip()
                    m = file_regex.search(title) or file_regex.search(link)
                    if m and link:
                        rss_candidates.append((int(m.group(1)), link))
                rss_candidates.sort(key=lambda x: x[0], reverse=True)
                for _, link in rss_candidates:
                    full_url = urljoin("https://www.enexgroup.gr", link.replace("&amp;", "&"))
                    dl = context.request.get(full_url, timeout=60000)
                    if dl.status == 200 and len(dl.body()) > 2000:
                        browser.close()
                        return dl.body()

            browser.close()
    except Exception as e:
        print(f"[DEBUG] Playwright error: {e}", flush=True)

    return None

def process_results(xlsx_bytes: bytes, delivery_date: dt.date):
    df = pd.read_excel(io.BytesIO(xlsx_bytes))
    
    # Φιλτράρισμα Ελλάδας
    if "BIDDING_ZONE" in df.columns:
        df = df[df["BIDDING_ZONE"].astype(str).str.upper() == "GR"].copy()
    elif "BIDDING_ZONE_DESCR" in df.columns:
        df = df[df["BIDDING_ZONE_DESCR"].astype(str).str.upper().str.contains("GR|GREECE", na=False)].copy()

    df["MCP"] = pd.to_numeric(df["MCP"], errors="coerce")
    df["DELIVERY_MTU"] = pd.to_datetime(df["DELIVERY_MTU"], errors="coerce")
    df["DDAY"] = pd.to_datetime(df["DDAY"].astype(str), format="%Y%m%d", errors="coerce").dt.date

    df = df[df["DDAY"] == delivery_date].copy()
    df = df.groupby("DELIVERY_MTU", as_index=False)["MCP"].min()
    df["ATHENS_TIME"] = df["DELIVERY_MTU"] + dt.timedelta(hours=1)
    df["HOUR_GR"] = df["ATHENS_TIME"].dt.hour
    df = df[(df["HOUR_GR"] >= PARK_START_HOUR) & (df["HOUR_GR"] <= PARK_END_HOUR)].copy()

    min_row = df.loc[df["MCP"].idxmin()] if not df.empty else None
    max_row = df.loc[df["MCP"].idxmax()] if not df.empty else None
    avg_price = df["MCP"].mean() if not df.empty else 0.0

    negatives = df[df["MCP"] < 0].sort_values("ATHENS_TIME")
    zeros = df[df["MCP"] == 0].sort_values("ATHENS_TIME")

    stats = {
        "min_price_kwh": (min_row["MCP"] / 1000.0) if min_row is not None else 0,
        "min_time": min_row["ATHENS_TIME"].strftime("%H:%M") if min_row is not None else "--:--",
        "max_price_kwh": (max_row["MCP"] / 1000.0) if max_row is not None else 0,
        "max_time": max_row["ATHENS_TIME"].strftime("%H:%M") if max_row is not None else "--:--",
        "avg_price_kwh": avg_price / 1000.0
    }

    return negatives, zeros, stats

def main():
    now_gr = dt.datetime.now(TZ_GR)
    tomorrow = now_gr.date() + dt.timedelta(days=1)
    yyyymmdd = tomorrow.strftime("%Y%m%d")
    cutoff_dt = dt.datetime.combine(now_gr.date(), CUTOFF_TIME_GR, tzinfo=TZ_GR)
    print(f"[DEBUG] Looking for delivery date: {tomorrow} ({yyyymmdd})", flush=True)

    while True:
        xlsx = try_download_xlsx(yyyymmdd)
        if xlsx is None:
            if dt.datetime.now(TZ_GR) >= cutoff_dt:
                print("[DEBUG] Cutoff reached, exiting.", flush=True)
                return
            print(f"[DEBUG] Not found yet, sleeping {RETRY_EVERY_SEC}s...", flush=True)
            time.sleep(RETRY_EVERY_SEC)
            continue

        neg_df, zero_df, stats = process_results(xlsx, tomorrow)
        
        neg_hours = len(neg_df) / 4.0
        zero_hours = len(zero_df) / 4.0

        if neg_df.empty and zero_df.empty:
            header_summary = "ΣΥΝΟΨΗ: Καμία αρνητική και καμία μηδενική τιμή."
        else:
            header_summary = f"ΣΥΝΟΨΗ: {neg_hours:.2f} ώρες αρνητικές και {zero_hours:.2f} ώρες μηδενικές."

        subject = f"EnEx Group DAM {tomorrow} – {header_summary}"
        
        body = f"{header_summary}\n"
        body += f"Ημερομηνία: {tomorrow} | Διάστημα: 06:00 - 21:00 (Ώρα Ελλάδας)\n\n"

        if not neg_df.empty:
            body += "--- ΑΡΝΗΤΙΚΕΣ ΤΙΜΕΣ ---\n"
            for r in neg_df.itertuples():
                body += f"{r.ATHENS_TIME.strftime('%H:%M')} | Τιμή: {r.MCP / 1000.0:.4f} €/kWh\n"
            body += "\n"
        
        if not zero_df.empty:
            body += "--- ΜΗΔΕΝΙΚΕΣ ΤΙΜΕΣ ---\n"
            for r in zero_df.itertuples():
                body += f"{r.ATHENS_TIME.strftime('%H:%M')} | Τιμή: 0.0000 €/kWh\n"
            body += "\n"

        body += "--- ΣΤΑΤΙΣΤΙΚΑ ΗΜΕΡΑΣ ---\n"
        body += f"• Χαμηλότερη τιμή: {stats['min_price_kwh']:.4f} €/kWh (στις {stats['min_time']})\n"
        body += f"• Υψηλότερη τιμή:  {stats['max_price_kwh']:.4f} €/kWh (στις {stats['max_time']})\n"
        body += f"• Μέση τιμή ημέρας: {stats['avg_price_kwh']:.4f} €/kWh\n"

        send_mail(subject, body)
        print("[DEBUG] Email sent successfully!", flush=True)
        return

if __name__ == "__main__":
    main()
