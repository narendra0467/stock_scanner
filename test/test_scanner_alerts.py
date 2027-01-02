import os
import unittest
from unittest.mock import patch
from src.scanner.send_alerts import send


class ScannerMailTests(unittest.TestCase):
    @patch("src.scanner.send_alerts.smtplib.SMTP_SSL")
    def test_rejects_non_personal_address_and_quiet_days(self, mail):
        with patch.dict(os.environ, {"MOVERS_GMAIL": "test@example.org", "MOVERS_APP_PASSWORD": "test"}):
            with self.assertRaises(ValueError):
                send("Example event")
            send(" ")
        mail.assert_not_called()

    @patch("src.scanner.send_alerts.smtplib.SMTP_SSL")
    def test_recipient_is_always_sender(self, mail):
        with patch.dict(os.environ, {"MOVERS_GMAIL": "test@gmail.com", "MOVERS_APP_PASSWORD": "test"}):
            send("One event")
        message = mail.return_value.__enter__.return_value.send_message.call_args.args[0]
        self.assertEqual(message["To"], "test@gmail.com")
        self.assertEqual(message["To"], message["From"])
