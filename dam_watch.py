#!/usr/bin/env python3
import os, io, time, datetime as dt
import requests
import pandas as pd
import smtplib
from email.message import EmailMessage
from zoneinfo import ZoneInfo

# ===== ΡΥΘΜΙΣΕΙΣ =====
TZ_GR = ZoneInfo("Europe/Athens")

# Ώρες λειτουργίας πάρκου σε ώρα Ελλάδας (06:00 έως 20:59)
PARK_START_HOUR = 6
PARK_END_HOUR   = 20 

RETRY_EVERY_SEC = 10 * 60 
CUTOFF_TIME_GR  = dt.time(18, 0)

BASE_URL = "https://www.enexgroup.gr/documents/20126/200106/{d}_EL-DAM_Results_EN_v{ver:02d}.xlsx"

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
    for ver in range(9, 0, -1):
        url = BASE_URL.format(d=yyyymmdd, ver=ver)
        try:
            r = requests.get(url, timeout=60)
            if r.status_code == 200 and len(r.content) > 2000:
                return r.content
        except:
            pass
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
    
    # Ομαδοποίηση ανά 15λεπτο για αποφυγή διπλότυπων
    df = df.groupby("DELIVERY_MTU", as_index=False)["MCP"].min()
    
    # Μετατροπή CET/CEST -> Ώρα Ελλάδας (+1 ώρα)
    df["ATHENS_TIME"] = df["DELIVERY_MTU"] + dt.timedelta(hours=1)
    
    # Φιλτράρισμα ωρών ημέρας με βάση την ώρα Ελλάδας
    df["HOUR_GR"] = df["ATHENS_TIME"].dt.hour
    df = df[(df["HOUR_GR"] >= PARK_START_HOUR) & (df["HOUR_GR"] <= PARK_END_HOUR)].copy()

    negatives = df[df["MCP"] < 0].sort_values("ATHENS_TIME")
    zeros = df[df["MCP"] == 0].sort_values("ATHENS_TIME")

    return negatives, zeros

def main():
    now_gr = dt.datetime.now(TZ_GR)
    tomorrow = now_gr.date() + dt.timedelta(days=1)
    yyyymmdd = tomorrow.strftime("%Y%m%d")
    cutoff_dt = dt.datetime.combine(now_gr.date(), CUTOFF_TIME_GR, tzinfo=TZ_GR)

    while True:
        xlsx = try_download_xlsx(yyyymmdd)
        if xlsx is None:
            if dt.datetime.now(TZ_GR) >= cutoff_dt:
                return
            time.sleep(RETRY_EVERY_SEC)
            continue

        neg_df, zero_df = process_results(xlsx, tomorrow)
        
        subject = f"EnEx Group DAM {tomorrow} – Ενημέρωση Τιμών"
        body = f"Αποτελέσματα για την ημέρα: {tomorrow}\nΔιάστημα ελέγχου (Ώρα Ελλάδας): 06:00 - 21:00\n\n"

        if neg_df.empty and zero_df.empty:
            body += "ΕΝΗΜΕΡΩΣΗ: Καμία αρνητική και καμία μηδενική τιμή."
        else:
            if not neg_df.empty:
                body += "--- ΑΡΝΗΤΙΚΕΣ ΤΙΜΕΣ ---\n"
                for r in neg_df.itertuples():
                    body += f"{r.ATHENS_TIME.strftime('%H:%M')} | Τιμή: {r.MCP:.2f} €/MWh\n"
                body += "\n"
            
            if not zero_df.empty:
                body += "--- ΜΗΔΕΝΙΚΕΣ ΤΙΜΕΣ ---\n"
                for r in zero_df.itertuples():
                    body += f"{r.ATHENS_TIME.strftime('%H:%M')} | Τιμή: 0.00 €/MWh\n"
                body += "\n"
            
            neg_hours = len(neg_df) / 4.0
            zero_hours = len(zero_df) / 4.0
            body += f"----------------------\n"
            body += f"ΣΥΝΟΛΟ: {neg_hours:.2f} ώρες αρνητικές και {zero_hours:.2f} ώρες μηδενικές."

        send_mail(subject, body)
        return

if __name__ == "__main__":
    main()
