#!/usr/bin/env python3
import os, io, time, datetime as dt
import requests
import pandas as pd
import smtplib
from email.message import EmailMessage
from zoneinfo import ZoneInfo

# ===== ΡΥΘΜΙΣΕΙΣ =====
TZ_GR  = ZoneInfo("Europe/Athens")

PARK_START_HOUR = 6
PARK_END_HOUR   = 20   # έως 20:59

RETRY_EVERY_SEC = 10 * 60
CUTOFF_TIME_GR  = dt.time(20, 0)

BASE_URL = "https://www.enexgroup.gr/documents/20126/200106/{d}_EL-DAM_Results_EN_v{ver:02d}.xlsx"

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587
SMTP_USER = os.getenv("SMTP_USER")
SMTP_PASS = os.getenv("SMTP_PASS")
MAIL_TO   = os.getenv("MAIL_TO")
# =====================


def send_mail(subject: str, body: str):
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


def try_download_xlsx(yyyymmdd: str) -> bytes | None:
    for ver in range(9, 0, -1):
        url = BASE_URL.format(d=yyyymmdd, ver=ver)
        try:
            r = requests.get(url, timeout=60)
            if r.status_code == 200 and len(r.content) > 2000:
                return r.content
        except requests.RequestException:
            pass
    return None


def compute_negative_intervals(xlsx_bytes: bytes, delivery_date: dt.date) -> list[str]:

    df = pd.read_excel(io.BytesIO(xlsx_bytes))

    # ---- Ελλάδα (πιο ασφαλές φίλτρο) ----
    if "BIDDING_ZONE" in df.columns:
        df = df[df["BIDDING_ZONE"].astype(str).str.upper() == "GR"].copy()
    elif "BIDDING_ZONE_DESCR" in df.columns:
        df = df[df["BIDDING_ZONE_DESCR"].astype(str).str.upper().str.contains("GR|GREECE", na=False)].copy()
    else:
        raise RuntimeError("Δεν βρέθηκε στήλη BIDDING_ZONE ή BIDDING_ZONE_DESCR")

    # ---- Υποχρεωτικές στήλες ----
    for c in ["DELIVERY_MTU", "MCP", "DDAY"]:
        if c not in df.columns:
            raise RuntimeError(f"Λείπει στήλη {c} στο Excel")

    # ---- Σωστό parsing ----
    df["MCP"] = pd.to_numeric(df["MCP"], errors="coerce")
    df["DELIVERY_MTU"] = pd.to_datetime(df["DELIVERY_MTU"], errors="coerce")

    # 🔥 ΣΩΣΤΟ DDAY PARSING (YYYYMMDD)
    df["DDAY"] = pd.to_datetime(
        df["DDAY"].astype(str),
        format="%Y%m%d",
        errors="coerce"
    ).dt.date

    df = df.dropna(subset=["MCP", "DELIVERY_MTU", "DDAY"])
    df = df[df["DDAY"] == delivery_date].copy()

    if df.empty:
        return []
