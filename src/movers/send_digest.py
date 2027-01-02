"""Deliver only to the personal Gmail mailbox configured by the repository owner."""
import os
import re
import smtplib
import ssl
import subprocess
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo


def due(periods, today):
    selected = {key.strip() for key in periods.split(",")}
    if not selected <= {"day", "week", "month"}:
        raise ValueError("Choose day, week or month in MOVERS_PERIODS.")
    return [key for key, enabled in (
        ("day", True), ("week", today.weekday() == 4), ("month", today.day == 1)
    ) if enabled and key in selected]


def main():
    address = os.getenv("MOVERS_GMAIL", "").strip()
    password = os.getenv("MOVERS_APP_PASSWORD", "").replace(" ", "")
    if not address or not password:
        print("Delivery is off. Configure MOVERS_GMAIL and MOVERS_APP_PASSWORD in Actions secrets.")
        return
    if not re.fullmatch(r"[a-zA-Z0-9._+-]+@gmail\.com", address, flags=re.I):
        raise ValueError("Only a personal Gmail address can send this digest.")
    today = datetime.now(ZoneInfo("America/New_York")).date()
    for period in due(os.getenv("MOVERS_PERIODS", "day"), today):
        # Keep the sender credentials out of the process that retrieves market data.
        content = subprocess.check_output(
            ["node", str(Path(__file__).with_name("digest.js")), period],
            env={"PATH": os.environ["PATH"]}, text=True, timeout=200,
        )
        message = EmailMessage()
        message["From"] = message["To"] = address
        message["Subject"] = f"{content.splitlines()[0]} · {today}"
        message.set_content(content)
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context(), timeout=30) as client:
            client.login(address, password)
            client.send_message(message)
        print("Delivered", period, "digest")


if __name__ == "__main__":
    main()
