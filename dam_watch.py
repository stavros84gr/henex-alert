#!/usr/bin/env python3
import os, io, time, datetime as dt
import requests
import pandas as pd
import smtplib
from email.message import EmailMessage
from zoneinfo import ZoneInfo

# ===== ΡΥΘΜΙΣΕΙΣ =====
TZ_GR  = ZoneInfo("Europe/Athens")
TZ_CET = ZoneInfo("Europe/Berlin")

PARK_START_HOUR = 6
PARK_END_HOUR   = 20

RETRY_EVERY_SEC = 10 * 60
CUTOFF_TIME_GR  = dt.time(20, 0)

BASE_URL = "https://www.enexgroup.gr/documents/20126/200106/{d}_EL-DAM_Results_EN_v{ver:02d}.xlsx"

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587
SMTP_USER = os.getenv("SMTP_USER")
SMTP_PASS = os.getenv("SMTP_PASS")
MAIL_TO   = os.getenv("MAIL_TO")

def send_mail(subject: str, body: str):
    print(f"--> Προσπάθεια αποστολής email: {subject}")
    if not (SMTP_USER and SMTP_PASS and MAIL_TO):
        raise RuntimeError("Λείπουν SMTP_USER/SMTP_PASS/MAIL_TO (GitHub Secrets)")

    msg = EmailMessage()
    msg["From"] = SMTP_USER
    msg["To"] = MAIL_TO
    msg["Subject"] = subject
    msg.set_content(body)

    with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as s:
        s.starttls()
        s.login(SMTP_USER, SMTP_PASS)
        s.send_message(msg)
    print("--> Το email στάλθηκε επιτυχώς!")

def try_download_xlsx(yyyymmdd: str) -> bytes | None:
    print(f"--> Αναζήτηση αρχείου για ημερομηνία: {yyyymmdd}")
    for ver in range(9, 0, -1):
        url = BASE_URL.format(d=yyyymmdd, ver=ver)
        try:
            r = requests.get(url, timeout=60)
            if r.status_code == 200 and len(r.content) > 2000:
                print(f"--> Βρέθηκε το αρχείο! (Version {ver:02d})")
                return r.content
        except requests.RequestException:
            pass
    print("--> Το αρχείο δεν βρέθηκε ακόμα στο site.")
    return None

def compute_negative_intervals(xlsx_bytes: bytes, delivery_date: dt.date) -> list[str]:
    print("--> Ανάλυση δεδομένων Excel...")
    df = pd.read_excel(io.BytesIO(xlsx_bytes))

    if "BIDDING_ZONE" in df.columns:
        df = df[df["BIDDING_ZONE"].astype(str).str.upper() == "GR"].copy()
    elif "BIDDING_ZONE_DESCR" in df.columns:
        df = df[df["BIDDING_ZONE_DESCR"].astype(str).str.upper().str.contains("GR|GREECE", na=False)].copy()
    else:
        raise RuntimeError("Δεν βρέθηκε στήλη BIDDING_ZONE")

    df["MCP"] = pd.to_numeric(df["MCP"], errors="coerce")
    df["DELIVERY_MTU"] = pd.to_datetime(df["DELIVERY_MTU"], errors="coerce")
    df["DDAY"] = pd.to_datetime(df["DDAY"].astype(str), format="%Y%m%d", errors="coerce").dt.date

    df = df.dropna(subset=["MCP", "DELIVERY_MTU", "DDAY"])
    df = df[df["DDAY"] == delivery_date].copy()

    df["HOUR"] = df["DELIVERY_MTU"].dt.hour
    df = df[(df["HOUR"] >= PARK_START_HOUR) & (df["HOUR"] <= PARK_END_HOUR) & (df["MCP"] < 0)].copy()

    if df.empty:
        return []

    g = df.groupby("DELIVERY_MTU", as_index=False)["MCP"].min().sort_values("DELIVERY_MTU")
    return [f"{r.DELIVERY_MTU.strftime('%H:%M')} | MCP = {r.MCP:.2f} €/MWh" for r in g.itertuples()]

def main():
    print("--- ΕΝΑΡΞΗ SCRIPT ---")
    now_gr = dt.datetime.now(TZ_GR)
    tomorrow = now_gr.date() + dt.timedelta(days=1)
    yyyymmdd = tomorrow.strftime("%Y%m%d")
    print(f"Ώρα Ελλάδας: {now_gr.strftime('%Y-%m-%d %H:%M:%S')}")

    cutoff_dt = dt.datetime.combine(now_gr.date(), CUTOFF_TIME_GR, tzinfo=TZ_GR)
    sent_not_yet = False

    while True:
        xlsx = try_download_xlsx(yyyymmdd)

        if xlsx is None:
            if not sent_not_yet:
                send_mail(f"HEnEx DAM {tomorrow.isoformat()} – Εκκρεμεί το Excel", "Το αρχείο δεν ανέβηκε ακόμα. Θα συνεχίσω να ελέγχω.")
                sent_not_yet = True

            if dt.datetime.now(TZ_GR) >= cutoff_dt:
                print("--> Cutoff time έφτασε. Σταματάω για σήμερα.")
                return

            print(f"--> Αναμονή {RETRY_EVERY_SEC/60} λεπτά...")
            time.sleep(RETRY_EVERY_SEC)
            continue

        neg_lines = compute_negative_intervals(xlsx, tomorrow)
        if not neg_lines:
            send_mail(f"HEnEx DAM {tomorrow.isoformat()} – ΟΚ", "Δεν υπάρχουν αρνητικές τιμές.")
        else:
            send_mail(f"HEnEx DAM {tomorrow.isoformat()} – ΠΡΟΣΟΧΗ: Αρνητικές τιμές", "\n".join(neg_lines))
        
        print("--- ΟΛΟΚΛΗΡΩΣΗ SCRIPT ---")
        return

if __name__ == "__main__":
    main()
