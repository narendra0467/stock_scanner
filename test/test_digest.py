import os
import subprocess
import unittest
from datetime import date
from unittest.mock import patch

from src.movers.send_digest import due, main


class DigestTest(unittest.TestCase):
    def test_daily_includes_holidays_and_weekends(self):
        self.assertEqual(due("day", date(2027, 1, 1)), ["day"])
        self.assertEqual(due("day", date(2027, 1, 2)), ["day"])
        self.assertEqual(due("day", date(2027, 1, 3)), ["day"])
        self.assertEqual(due("week,month", date(2027, 1, 1)), ["week", "month"])
        self.assertEqual(due("week,month", date(2027, 1, 2)), [])

    @patch("src.movers.send_digest.smtplib.SMTP_SSL")
    @patch("src.movers.send_digest.subprocess.check_output")
    def test_no_delivery_without_personal_mailbox(self, scan, mail):
        with patch.dict(os.environ, {"MOVERS_GMAIL":"", "MOVERS_APP_PASSWORD":""}):
            main()
        with patch.dict(os.environ, {"MOVERS_GMAIL":"work@example.org", "MOVERS_APP_PASSWORD":"test"}):
            with self.assertRaises(ValueError):
                main()
        scan.assert_not_called()
        mail.assert_not_called()

    @patch.dict(os.environ, {"MOVERS_GMAIL":"test@gmail.com", "MOVERS_APP_PASSWORD":"test", "MOVERS_PERIODS":"day"})
    @patch("src.movers.send_digest.smtplib.SMTP_SSL")
    @patch("src.movers.send_digest.subprocess.check_output")
    def test_refresh_before_delivery_only_to_sender(self, scan, mail):
        scan.side_effect = subprocess.CalledProcessError(1, "node")
        with self.assertRaises(subprocess.CalledProcessError):
            main()
        mail.assert_not_called()
        scan.side_effect = None
        scan.return_value = "Biggest Movers · Latest session\nPrices"
        main()
        self.assertEqual(scan.call_args.args[0][-1], "day")
        self.assertNotIn("MOVERS_APP_PASSWORD", scan.call_args.kwargs["env"])
        client = mail.return_value.__enter__.return_value
        client.send_message.assert_called_once()
        message = client.send_message.call_args.args[0]
        self.assertEqual(message["To"], "test@gmail.com")
        self.assertEqual(message["To"], message["From"])
        self.assertIn("Latest session", message["Subject"])
