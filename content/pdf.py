"""Lead magnet PDFs: the approved text, laid out cleanly with the client's name, ready to give away."""
import io
import re

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Flowable, ListFlowable, ListItem, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from xml.sax.saxutils import escape

ACCENT = colors.HexColor("#B4471F")


class Box(Flowable):
    """A hollow square to tick with a pen (drawn, so it needs no special font)."""
    def __init__(self, size=9):
        super().__init__()
        self.size = size
        self.width = self.height = size

    def draw(self):
        self.canv.setStrokeColor(colors.HexColor("#444444"))
        self.canv.setLineWidth(0.9)
        self.canv.rect(0, 1, self.size, self.size, stroke=1, fill=0)


def _inline(text):
    t = escape(text)
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
    return re.sub(r"(?<!\*)\*(?!\*)(.+?)\*", r"<i>\1</i>", t)


def build(title, body, business, website="", accent=None):
    buf = io.BytesIO()
    ss = getSampleStyleSheet()
    accent = colors.HexColor(accent) if accent else ACCENT
    h1 = ParagraphStyle("h1", parent=ss["Title"], textColor=accent, fontSize=24, leading=29, spaceAfter=6, alignment=0)
    h2 = ParagraphStyle("h2", parent=ss["Heading2"], textColor=colors.HexColor("#222222"), spaceBefore=12, spaceAfter=4)
    p = ParagraphStyle("p", parent=ss["BodyText"], fontSize=11, leading=15.5, spaceAfter=6)
    small = ParagraphStyle("s", parent=p, fontSize=9, textColor=colors.HexColor("#666666"))
    flow = [Paragraph(_inline(title), h1), Paragraph(_inline(business), small), Spacer(1, 14)]
    bullets = []

    def flush():
        if not bullets:
            return
        if any(box for _, box in bullets):  # a printable checklist: hollow boxes to tick by hand
            t = Table([[Box(), Paragraph(_inline(b), p)] for b, _ in bullets], colWidths=[18, None])
            t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                   ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
            flow.append(t)
        else:
            flow.append(ListFlowable([ListItem(Paragraph(_inline(b), p)) for b, _ in bullets], bulletType="bullet",
                                     start="•", leftIndent=14))
        bullets.clear()

    for line in (body or "").splitlines():
        s = line.strip()
        if not s:
            flush()
            continue
        if s.startswith("#"):
            flush()
            flow.append(Paragraph(_inline(s.lstrip("#").strip()), h2))
        elif re.match(r"^[-*•]\s+|^\[ ?\]\s+|^- \[ ?\]\s+", s):
            box = "[" in s[:5]
            bullets.append((re.sub(r"^(- )?\[ ?\]\s+|^[-*•]\s+", "", s), box))
        else:
            flush()
            flow.append(Paragraph(_inline(s), p))
    flush()

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 8.5)
        canvas.setFillColor(colors.HexColor("#888888"))
        canvas.drawString(inch * 0.85, inch * 0.5, f"{business}{(' · ' + website) if website else ''}")
        canvas.drawRightString(letter[0] - inch * 0.85, inch * 0.5, str(doc.page))
        canvas.restoreState()

    doc = SimpleDocTemplate(buf, pagesize=letter, leftMargin=inch * 0.85, rightMargin=inch * 0.85, topMargin=inch * 0.8,
                            bottomMargin=inch * 0.85, title=title, author=business)
    doc.build(flow, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()
