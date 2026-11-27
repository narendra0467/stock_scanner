"""Render the plain-English report as a PDF (ReportLab, built-in fonts, no external assets).

``render_pdf(result)`` -> bytes. Layout: the answer in a coloured box, the score on a 0-100 bar with the
pass mark, a seven-question report card, good / watch-out lists, the price check, the step-by-step plan
with a simple price chart showing the buy / stop / target lines, the competitor table and a glossary.
All text from the scan is escaped and reduced to characters the built-in fonts can draw.
"""

from __future__ import annotations

import io
from typing import Optional
from xml.sax.saxutils import escape

from reportlab.graphics.shapes import Drawing, Line, PolyLine, Rect, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from nrscanner import fmt
from nrscanner.models import PlainReport, ScanResult, StockAnalysis
from nrscanner.report.plain import build_plain_report

INK = colors.HexColor("#0b0b0b")
INK2 = colors.HexColor("#52514e")
MUTED = colors.HexColor("#898781")
LINE = colors.HexColor("#e1e0d9")
SOFT = colors.HexColor("#f4f4f1")
BLUE = colors.HexColor("#2a78d6")
TONE = {"positive": colors.HexColor("#0c7a0c"), "neutral": colors.HexColor("#a66a00"), "negative": colors.HexColor("#c0392b")}
TONE_BG = {"positive": colors.HexColor("#e8f5e8"), "neutral": colors.HexColor("#fdf3d9"), "negative": colors.HexColor("#fbe9e7")}
PAGE_WIDTH = LETTER[0] - 1.5 * inch

_REPLACE = {"≈": "about ", "→": "to", "−": "-", "≥": ">=", "≤": "<=", "▲": "", "▼": "", "✓": "yes", "✗": "no",
            " ": " ", " ": " ", " ": " "}


def safe(text: object) -> str:
    """Escaped text restricted to what the built-in PDF fonts can draw."""
    value = "" if text is None else str(text)
    for bad, good in _REPLACE.items():
        value = value.replace(bad, good)
    value = value.encode("cp1252", "replace").decode("cp1252")
    return escape(value)


def _styles() -> dict[str, ParagraphStyle]:
    base = dict(fontName="Helvetica", textColor=INK, alignment=TA_LEFT)
    return {
        "title": ParagraphStyle("title", fontName="Helvetica-Bold", fontSize=20, leading=24, textColor=INK),
        "meta": ParagraphStyle("meta", fontSize=9.5, leading=13, **{**base, "textColor": MUTED}),
        "answer": ParagraphStyle("answer", fontName="Helvetica-Bold", fontSize=17, leading=21, textColor=INK),
        "h2": ParagraphStyle("h2", fontName="Helvetica-Bold", fontSize=12.5, leading=16, textColor=INK, spaceBefore=10, spaceAfter=5),
        "body": ParagraphStyle("body", fontSize=10.5, leading=15, **base),
        "small": ParagraphStyle("small", fontSize=9, leading=12.5, **{**base, "textColor": INK2}),
        "cell": ParagraphStyle("cell", fontSize=9.8, leading=13.5, **base),
        "cellb": ParagraphStyle("cellb", fontName="Helvetica-Bold", fontSize=9.8, leading=13.5, textColor=INK),
        "tiny": ParagraphStyle("tiny", fontSize=8, leading=11, **{**base, "textColor": MUTED}),
    }


def _score_bar(score: float, gate: float, tone: str, width: float = PAGE_WIDTH, *,
               low: Optional[float] = None, high: Optional[float] = None) -> Drawing:
    """0-100 bar with the score filled in, the pass mark as a labelled tick and the likely range as a bracket."""
    drawing = Drawing(width, 44)
    left, right, y, height = 0.0, width, 16.0, 12.0
    span = right - left
    drawing.add(Rect(left, y, span, height, fillColor=LINE, strokeColor=None, rx=6, ry=6))
    filled = max(min(score, 100.0), 0.0) / 100.0 * span
    if filled > 2:
        drawing.add(Rect(left, y, filled, height, fillColor=TONE.get(tone, BLUE), strokeColor=None, rx=6, ry=6))
    if low is not None and high is not None and high > low:
        x0, x1 = left + max(low, 0.0) / 100.0 * span, left + min(high, 100.0) / 100.0 * span
        drawing.add(Rect(x0, y - 3, max(x1 - x0, 1.5), height + 6, fillColor=None, strokeColor=INK2, strokeWidth=0.9, rx=2, ry=2))
    gate_x = left + gate / 100.0 * span
    drawing.add(Line(gate_x, y - 4, gate_x, y + height + 4, strokeColor=INK, strokeWidth=1.4))
    drawing.add(String(gate_x, y + height + 7, f"pass mark {gate:.0f}", fontName="Helvetica", fontSize=8, fillColor=INK2, textAnchor="middle"))
    for mark in (0, 25, 50, 75, 100):
        drawing.add(String(left + mark / 100.0 * span, 3, str(mark), fontName="Helvetica", fontSize=7.5, fillColor=MUTED,
                           textAnchor="start" if mark == 0 else "end" if mark == 100 else "middle"))
    return drawing


def _price_chart(stock: StockAnalysis, width: float = PAGE_WIDTH, height: float = 170.0) -> Optional[Drawing]:
    """One year of closing prices with the plan's buy / stop / target prices as labelled lines."""
    candles = stock.chart.candles[-252:] if stock.chart and stock.chart.candles else []
    if len(candles) < 20:
        return None
    any_plan = stock.technical.plan if stock.technical and stock.technical.plan else None
    plan = any_plan if any_plan is not None and any_plan.has_entry else None
    ladder = any_plan.ladder if (any_plan is not None and plan is None) else None     # prices to watch on a "wait"
    closes = [c.c for c in candles]
    marks: list[tuple[str, float, colors.Color]] = []
    if plan:
        marks.append(("Buy", plan.entry, BLUE))
        marks.append(("Stop", plan.stop, TONE["negative"]))
        marks.extend((t.label, t.price, TONE["positive"]) for t in plan.targets)
    elif ladder is not None and ladder.buy and ladder.stop:
        marks.append(("Buy", ladder.buy, BLUE))
        marks.append(("Stop", ladder.stop, TONE["negative"]))
        marks.extend((t.label, t.price, TONE["positive"]) for t in ladder.targets)
    marks = [(label, price, colour) for label, price, colour in marks if price]
    low = min(closes + [m[1] for m in marks])
    high = max(closes + [m[1] for m in marks])
    pad = (high - low) * 0.06 or 1.0
    low, high = low - pad, high + pad
    plot_left, plot_right, plot_bottom, plot_top = 4.0, width - 96.0, 18.0, height - 8.0
    x = lambda i: plot_left + i / (len(closes) - 1) * (plot_right - plot_left)        # noqa: E731
    y = lambda v: plot_bottom + (v - low) / (high - low) * (plot_top - plot_bottom)    # noqa: E731
    drawing = Drawing(width, height)
    drawing.add(Rect(plot_left, plot_bottom, plot_right - plot_left, plot_top - plot_bottom, fillColor=colors.white, strokeColor=LINE, strokeWidth=0.6))
    points: list[float] = []
    for index, value in enumerate(closes):
        points.extend((x(index), y(value)))
    drawing.add(PolyLine(points, strokeColor=INK, strokeWidth=1.1))
    currency = stock.company.currency
    # Labels of prices that sit close together are spread apart so that every one stays readable.
    label_y: dict[int, float] = {}
    previous = None
    for index in sorted(range(len(marks)), key=lambda i: marks[i][1]):
        wanted = y(marks[index][1]) - 3
        previous = wanted if previous is None else max(wanted, previous + 9.5)
        label_y[index] = previous
    for index, (label, price, colour) in enumerate(marks):
        drawing.add(Line(plot_left, y(price), plot_right, y(price), strokeColor=colour, strokeWidth=0.9, strokeDashArray=[4, 3]))
        drawing.add(String(plot_right + 5, label_y[index], f"{label} {fmt.price(price, currency)}", fontName="Helvetica-Bold", fontSize=8, fillColor=colour))
    if not marks:
        drawing.add(String(plot_right + 5, y(closes[-1]) - 3, f"Now {fmt.price(closes[-1], currency)}", fontName="Helvetica-Bold", fontSize=8, fillColor=INK))
    drawing.add(String(plot_left, 5, candles[0].t, fontName="Helvetica", fontSize=7.5, fillColor=MUTED))
    drawing.add(String(plot_right, 5, candles[-1].t, fontName="Helvetica", fontSize=7.5, fillColor=MUTED, textAnchor="end"))
    return drawing


def _box(flowables: list, tone: str) -> Table:
    table = Table([[flowables]], colWidths=[PAGE_WIDTH])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), TONE_BG.get(tone, SOFT)), ("LINEBEFORE", (0, 0), (0, -1), 4, TONE.get(tone, BLUE)),
        ("LEFTPADDING", (0, 0), (-1, -1), 14), ("RIGHTPADDING", (0, 0), (-1, -1), 12),
        ("TOPPADDING", (0, 0), (-1, -1), 10), ("BOTTOMPADDING", (0, 0), (-1, -1), 11),
    ]))
    return table


def _bullets(items: list[str], style: ParagraphStyle) -> list:
    return [Paragraph(f"&bull;&nbsp;&nbsp;{safe(item)}", style) for item in items]


def render_pdf(result: ScanResult, plain: Optional[PlainReport] = None) -> bytes:
    """The plain-English report for the searched company as PDF bytes."""
    report = plain or result.plain or build_plain_report(result)
    stock = result.target
    st = _styles()
    story: list = []

    story.append(Paragraph(f"{safe(report.name)} ({safe(report.symbol)})", st["title"]))
    story.append(Paragraph(f"Stock report &middot; {safe(report.date)} &middot; share price {safe(report.price_text)} at the close", st["meta"]))
    if report.extended_text:
        story.append(Paragraph(safe(report.extended_text), st["meta"]))
    story.append(Spacer(1, 10))
    story.append(_box([Paragraph("SHOULD YOU BUY IT?", st["tiny"]), Spacer(1, 2), Paragraph(safe(report.answer), st["answer"]),
                       Spacer(1, 5), Paragraph(safe(report.answer_reason), st["body"])], report.answer_tone))

    if report.trust_points:
        level_tone = {"high": "positive", "medium": "neutral"}.get(report.trust_level, "negative")
        story.append(Paragraph("How reliable is this report?", st["h2"]))
        story.append(_box([Paragraph(f"<b>{safe(report.trust_label)}</b>", st["body"]), Spacer(1, 3),
                           Paragraph(safe(report.trust_headline), st["body"])], level_tone))
        rows, styles = [], [("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.5, LINE),
                            ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                            ("LEFTPADDING", (0, 0), (-1, -1), 6)]
        for index, point in enumerate(report.trust_points):
            colour = TONE.get(point.tone, INK2).hexval()[2:]
            rows.append([Paragraph(safe(point.question), st["cellb"]),
                         Paragraph(f'<font color="#{colour}"><b>{safe(point.answer)}</b></font><br/>{safe(point.text)}', st["cell"])])
            styles.append(("LINEBEFORE", (0, index), (0, index), 3, TONE.get(point.tone, INK2)))
        points = Table(rows, colWidths=[PAGE_WIDTH * 0.27, PAGE_WIDTH * 0.73])
        points.setStyle(TableStyle(styles))
        story.extend([Spacer(1, 6), points])
        if report.history_text:
            story.extend([Spacer(1, 6), Paragraph(safe(report.history_text), st["small"])])

    story.append(Paragraph("The score", st["h2"]))
    story.append(Paragraph(f"<b>{safe(report.score_text)}</b>", st["body"]))
    story.append(_score_bar(report.score, report.gate, "positive" if report.passed else report.answer_tone,
                            low=report.score_low, high=report.score_high))
    if report.score_range_text:
        story.append(Paragraph(safe(report.score_range_text), st["small"]))
    if report.what_it_does:
        story.append(Paragraph("What the company does", st["h2"]))
        story.append(Paragraph(safe(report.what_it_does), st["body"]))

    if report.report_card:
        rows = [[Paragraph("<b>Question</b>", st["small"]), Paragraph("<b>Grade</b>", st["small"]), Paragraph("<b>In plain words</b>", st["small"])]]
        styles = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.5, LINE), ("BACKGROUND", (0, 0), (-1, 0), SOFT),
                  ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6), ("LEFTPADDING", (0, 0), (-1, -1), 6)]
        for index, item in enumerate(report.report_card, start=1):
            colour = TONE.get(item.tone, INK2).hexval()[2:]
            rows.append([Paragraph(safe(item.question), st["cellb"]),
                         Paragraph(f'<font color="#{colour}"><b>{safe(item.rating)}</b></font>', st["cell"]),
                         Paragraph(safe(item.explanation), st["cell"])])
            styles.append(("BACKGROUND", (1, index), (1, index), TONE_BG.get(item.tone, SOFT)))
        card = Table(rows, colWidths=[PAGE_WIDTH * 0.27, PAGE_WIDTH * 0.13, PAGE_WIDTH * 0.60], repeatRows=1)
        card.setStyle(TableStyle(styles))
        story.append(Paragraph("Report card", st["h2"]))
        story.append(card)

    story.append(KeepTogether([Paragraph("Is the price fair?", st["h2"]),
                               _box([Paragraph(safe(report.price_check), st["body"])], report.price_tone)]))

    if report.good or report.watch_out:
        left = [Paragraph("<b>What is good</b>", st["cellb"]), Spacer(1, 3)] + (_bullets(report.good, st["cell"]) or [Paragraph("Nothing stands out.", st["cell"])])
        right = [Paragraph("<b>What to watch out for</b>", st["cellb"]), Spacer(1, 3)] + (_bullets(report.watch_out, st["cell"]) or [Paragraph("Nothing serious.", st["cell"])])
        two = Table([[left, right]], colWidths=[PAGE_WIDTH / 2.0, PAGE_WIDTH / 2.0])
        two.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (0, 0), 12)]))
        story.append(Spacer(1, 10))
        story.append(two)

    plan_block: list = [Paragraph("What to do", st["h2"]),
                        _box([Paragraph(f"<b>{safe(report.plan_title)}</b>", st["body"]), Spacer(1, 3),
                              Paragraph(safe(report.plan_intro), st["body"])], report.plan_tone)]
    if report.plan_steps:
        rows = [[Paragraph(safe(step.title), st["cellb"]), Paragraph(safe(step.text), st["cell"])] for step in report.plan_steps]
        steps = Table(rows, colWidths=[PAGE_WIDTH * 0.26, PAGE_WIDTH * 0.74])
        steps.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.5, LINE),
                                   ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6), ("LEFTPADDING", (0, 0), (-1, -1), 6)]))
        plan_block.extend([Spacer(1, 6), steps])
    story.append(KeepTogether(plan_block[:2]))
    story.extend(plan_block[2:])
    has_prices = len(report.levels) > 1
    if has_prices:
        colour_of = {"buy": "positive", "target": "positive", "support": "positive", "stop": "negative"}
        rows = [[Paragraph(f"<b>{label}</b>", st["small"]) for label in ("What", "Price", "What it means")]]
        styles = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.5, LINE), ("BACKGROUND", (0, 0), (-1, 0), SOFT),
                  ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6), ("LEFTPADDING", (0, 0), (-1, -1), 6)]
        for index, level in enumerate(report.levels, start=1):
            tone = colour_of.get(level.kind, "")
            rows.append([Paragraph(safe(level.label), st["cellb"]), Paragraph(f"<b>{safe(level.price)}</b>", st["cell"]),
                         Paragraph(safe(level.note), st["cell"])])
            styles.append(("LINEBEFORE", (0, index), (0, index), 3, TONE.get(tone, LINE)))
        prices = Table(rows, colWidths=[PAGE_WIDTH * 0.30, PAGE_WIDTH * 0.22, PAGE_WIDTH * 0.48], repeatRows=1)
        prices.setStyle(TableStyle(styles))
        story.append(KeepTogether([Paragraph(safe(report.levels_title), st["h2"]),
                                   _box([Paragraph(safe(report.levels_intro), st["body"])], report.levels_tone),
                                   Spacer(1, 6), prices]))
    chart = _price_chart(stock)
    if chart is not None:
        story.append(KeepTogether([Spacer(1, 8), Paragraph("Share price over the last year" + (", with the key prices listed above" if has_prices and any(lv.kind in ("stop", "target") for lv in report.levels) else ""), st["small"]),
                                   Spacer(1, 3), chart]))

    if report.trust_checks:
        marks = {"pass": ("Passed", "positive"), "warn": ("Note", "neutral"), "fail": ("Failed", "negative"), "skip": ("Not checked", "")}
        order = {"fail": 0, "warn": 1, "pass": 2, "skip": 3}
        rows = [[Paragraph("<b>Result</b>", st["small"]), Paragraph("<b>Check</b>", st["small"]), Paragraph("<b>What we found</b>", st["small"])]]
        styles = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.5, LINE), ("BACKGROUND", (0, 0), (-1, 0), SOFT),
                  ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4), ("LEFTPADDING", (0, 0), (-1, -1), 6)]
        for check in sorted(report.trust_checks, key=lambda c: order.get(c.status, 9)):
            word, tone = marks.get(check.status, ("", ""))
            colour = TONE.get(tone, INK2).hexval()[2:]
            rows.append([Paragraph(f'<font color="#{colour}"><b>{word}</b></font>', st["small"]),
                         Paragraph(safe(check.title), st["small"]), Paragraph(safe(check.detail), st["small"])])
        table = Table(rows, colWidths=[PAGE_WIDTH * 0.13, PAGE_WIDTH * 0.31, PAGE_WIDTH * 0.56], repeatRows=1)
        table.setStyle(TableStyle(styles))
        ran = [c for c in report.trust_checks if c.status != "skip"]
        story.append(Paragraph(f"The checks behind this report ({sum(1 for c in ran if c.status == 'pass')} of {len(ran)} passed)", st["h2"]))
        if report.trust_source:
            story.append(Paragraph(safe(report.trust_source) + (f" {safe(report.trust_source_url)}" if report.trust_source_url else ""), st["small"]))
            story.append(Spacer(1, 4))
        story.append(table)
    if report.evidence:
        story.append(Paragraph("What has been tested about this method, and what has not", st["h2"]))
        story.extend(_bullets(report.evidence, st["small"]))

    if len(report.peers) > 1:
        rows = [[Paragraph(f"<b>{label}</b>", st["small"]) for label in ("Company", "Score", "Passes?", "Price", "Our view")]]
        styles = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.5, LINE), ("BACKGROUND", (0, 0), (-1, 0), SOFT),
                  ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5), ("LEFTPADDING", (0, 0), (-1, -1), 6)]
        for index, peer in enumerate(report.peers, start=1):
            mark = " (your search)" if peer.is_target else ""
            rows.append([Paragraph(f"<b>{safe(peer.symbol)}</b>{safe(mark)}<br/>{safe(peer.name)}", st["cell"]),
                         Paragraph(f"{fmt.score(peer.score)} ({safe(peer.grade)})", st["cell"]),
                         Paragraph("Can't say" if not peer.reliable else ("Only just" if peer.passed else "Just short") if peer.borderline
                                   else ("Yes" if peer.passed else "No"), st["cell"]), Paragraph(safe(peer.price_view), st["cell"]),
                         Paragraph(safe(peer.one_liner), st["cell"])])
            if peer.is_target:
                styles.append(("BACKGROUND", (0, index), (-1, index), colors.HexColor("#eef4fc")))
        table = Table(rows, colWidths=[PAGE_WIDTH * 0.32, PAGE_WIDTH * 0.12, PAGE_WIDTH * 0.10, PAGE_WIDTH * 0.16, PAGE_WIDTH * 0.30], repeatRows=1)
        table.setStyle(TableStyle(styles))
        story.append(KeepTogether([Paragraph("How it compares with its competitors", st["h2"]),
                                   Paragraph(safe(report.best_pick), st["body"]), Spacer(1, 6), table]))

    if report.glossary:
        story.append(Paragraph("Words used in this report", st["h2"]))
        for term in report.glossary:
            story.append(Paragraph(f"<b>{safe(term.term)}</b> &mdash; {safe(term.meaning)}", st["small"]))
            story.append(Spacer(1, 2))
    story.append(Spacer(1, 10))
    story.append(Paragraph(safe(report.disclaimer), st["tiny"]))

    def footer(canvas, document) -> None:
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(MUTED)
        canvas.drawString(0.75 * inch, 0.5 * inch, f"NR Stock Scanner - {report.symbol} - {report.date}".encode("cp1252", "replace").decode("cp1252"))
        canvas.drawRightString(LETTER[0] - 0.75 * inch, 0.5 * inch, f"Page {document.page}")
        canvas.restoreState()

    buffer = io.BytesIO()
    document = SimpleDocTemplate(buffer, pagesize=LETTER, leftMargin=0.75 * inch, rightMargin=0.75 * inch,
                                 topMargin=0.7 * inch, bottomMargin=0.8 * inch,
                                 title=f"{report.symbol} stock report", author="NR Stock Scanner")
    document.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()
