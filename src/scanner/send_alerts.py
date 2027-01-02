"""Send the scheduled scanner summary exclusively to the personal sender."""
import os
import re
import smtplib
import ssl
import sys
from email.message import EmailMessage


def send(body):
    address = os.getenv("MOVERS_GMAIL", "").strip()
    password = os.getenv("MOVERS_APP_PASSWORD", "").replace(" ", "")
    if not body.strip():
        return
    if not password or not re.fullmatch(r"[a-zA-Z0-9._+-]+@gmail\.com", address, flags=re.I):
        raise ValueError("Personal Gmail settings required.")
    message = EmailMessage()
    message["To"] = message["From"] = address
    message["Subject"] = "Stock Scanner · Watchlist changes and upcoming earnings"
    message.set_content(body)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ssl.create_default_context(), timeout=30) as client:
        client.login(address, password)
        client.send_message(message)


if __name__ == "__main__":
    send(sys.stdin.read())
