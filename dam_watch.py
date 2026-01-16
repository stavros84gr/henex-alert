#!/usr/bin/env python3
import os, io, time, datetime as dt
import requests
import pandas as pd
import smtplib
from email.message import EmailMessage
from zoneinfo import ZoneInfo

# ===== ΡΥΘΜΙΣΕΙΣ =====
TZ_GR  = ZoneInfo("Europe/Athens")
TZ_CET = ZoneInfo("Europe/Berlin")  # CET/CEST

PARK_START = dt.time(6, 0)
PARK_END   = dt.time(20, 0)

# Προσπάθειες: κάθε 10 λεπτά μέχρι 20:00 ώρα Ελλάδας (ρυθμίζεις αν θες)
RETRY_EVERY_SEC = 10 * 60
CUTOFF_TIME_GR  = dt.time(20, 0)

# HEnEx URL pattern (δοκιμάζουμε v09..v01)
BASE_URL = "https://www.enexgroup.gr/documents/20126/200106/{d}_EL-DAM_Results_EN_v{ver:02d}.xlsx"

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587
SMTP_USER = os.getenv("SMTP_USER")
SMTP_PASS = os.getenv("SMTP_PASS")
MAIL_TO   = os.getenv("MAIL_TO")  # μπορεί να είναι "a@gmail.com,b@gmail.com"

# =====================

def send_mail(subject: str, body: str):
    if not (SMTP_USER and SMTP_PASS and MAIL_TO):
        raise RuntimeError("Λείπουν SMTP_USER/SMTP_PASS/MAIL_TO env vars")

    msg = EmailMessage()
    msg["From"] = SMTP_USER
    msg["To"] = MAIL_TO  # δέχεται και "a,b"
    msg["Subject"] = subject
    msg.set_content(body)

    with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as s:
        s.starttls()
        s.login(SMTP_USER, SMTP_PASS)
        s.send_message(msg)

def try_download_xlsx(yyyymmdd: str) -> bytes | None:
    # δοκιμή από v09 προς v01 (η HEnEx ανεβάζει διορθωτικές εκδόσεις)
    for ver in range(9, 0, -1):
        url = BASE_URL.format(d=yyyymmdd, ver=ver)
        try:
            r = requests.get(url, timeout=60)  # μεγαλύτερο timeout για να μη βγάζει εύκολα read timeout
            if r.status_code == 200 and len(r.content) > 2000:
                return r.content
        except requests.RequestException:
            # θα ξαναπροσπαθήσουμε αργότερα
            pass
    return None

def compute_negative_intervals(xlsx_bytes: bytes, delivery_date: dt.date) -> list[str]:
    df = pd.read_excel(io.BytesIO(xlsx_bytes))

    # Ελλάδα
    if "BIDDING_ZONE_DESCR" not in df.columns:
        raise RuntimeError("Δεν βρέθηκε στήλη BIDDING_ZONE_DESCR στο Excel")
    df = df[df["BIDDING_ZONE_DESCR"].astype(str).str.upper().str.contains("GR|GREECE", na=False)].copy()

    # Απαραίτητα πεδία
    for c in ["DELIVERY_MTU", "MCP", "DDAY"]:
        if c not in df.columns:
            raise RuntimeError(f"Λείπει στήλη {c} στο Excel")

    df["MCP"] = pd.to_numeric(df["MCP"], errors="coerce")
    df["DELIVERY_MTU"] = pd.to_datetime(df["DELIVERY_MTU"], errors="coerce")
    df["DDAY"] = pd.to_datetime(df["DDAY"], errors="coerce").dt.date
    df = df.dropna(subset=["MCP", "DELIVERY_MTU", "DDAY"])
    df = df[df["DDAY"] == delivery_date].copy()

    # CET/CEST -> Ελλάδα
    df["DT_GR"] = df["DELIVERY_MTU"].apply(lambda x: x.replace(tzinfo=TZ_CET).astimezone(TZ_GR))

    # Μόνο 06:00–20:00 και μόνο αρνητικά
    df = df[
        (df["DT_GR"].dt.time >= PARK_START) &
        (df["DT_GR"].dt.time <= PARK_END) &
        (df["MCP"] < 0)
    ].copy()

    if df.empty:
        return []

    # Unique ανά 15λεπτο (κρατάμε min MCP)
    g = df.groupby("DT_GR", as_index=False)["MCP"].min().sort_values("DT_GR")
    return [f"{r.DT_GR.strftime('%H:%M')}  |  MCP = {r.MCP:.2f} €/MWh" for r in g.itertuples()]

def main():
    now_gr = dt.datetime.now(TZ_GR)
if now_gr.hour != 14:
    print(f"Not 14:00 in Greece (now: {now_gr}). Exiting.")
    return

    now_gr = dt.datetime.now(TZ_GR)
    tomorrow = now_gr.date() + dt.timedelta(days=1)
    yyyymmdd = tomorrow.strftime("%Y%m%d")

    # cutoff για να μην τρέχει όλη νύχτα
    cutoff_dt = dt.datetime.combine(now_gr.date(), CUTOFF_TIME_GR, tzinfo=TZ_GR)
    # Αν τρέξει μετά τις 20:00, cutoff = τώρα+2 ώρες (ασφάλεια)
    if now_gr > cutoff_dt:
        cutoff_dt = now_gr + dt.timedelta(hours=2)

    sent_not_yet = False

    while True:
        xlsx = try_download_xlsx(yyyymmdd)

        if xlsx is None:
            if not sent_not_yet:
                send_mail(
                    f"HEnEx DAM {tomorrow.isoformat()} – Το Excel δεν έχει ανέβει ακόμα",
                    "Δεν βρέθηκε ακόμα το αρχείο EL-DAM_Results για αύριο.\n"
                    "Θα συνεχίσω να ελέγχω και μόλις ανέβει θα στείλω νέο email με τις τιμές (06:00–20:00)."
                )
                sent_not_yet = True

            if dt.datetime.now(TZ_GR) >= cutoff_dt:
                # σταματάμε χωρίς άλλο spam
                return

            time.sleep(RETRY_EVERY_SEC)
            continue

        # Βρέθηκε Excel -> υπολογισμός
        neg_lines = compute_negative_intervals(xlsx, tomorrow)
        if not neg_lines:
            send_mail(
                f"HEnEx DAM {tomorrow.isoformat()} – Καμία αρνητική τιμή (06:00–20:00)",
                "Το Excel ανέβηκε.\nΔεν υπάρχουν αρνητικές τιμές MCP στο 06:00–20:00 (ώρα Ελλάδας)."
            )
        else:
            send_mail(
                f"HEnEx DAM {tomorrow.isoformat()} – ΑΡΝΗΤΙΚΕΣ τιμές (06:00–20:00)",
                "Το Excel ανέβηκε. Αρνητικές τιμές MCP (ώρα Ελλάδας) στο 06:00–20:00:\n\n"
                + "\n".join(neg_lines)
            )
        return

if __name__ == "__main__":
    main()

