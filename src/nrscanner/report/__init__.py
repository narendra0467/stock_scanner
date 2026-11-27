"""The beginner's report: the scan retold in plain English, on screen and as a downloadable PDF.

    build_plain_report(result) -> PlainReport
    render_pdf(result)         -> bytes
"""

from nrscanner.report.pdf import render_pdf
from nrscanner.report.plain import build_plain_report

__all__ = ["build_plain_report", "render_pdf"]
