"""Render the three explicitly separated design pages to a reproducible PDF."""

from html import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import PageBreak, Paragraph, Preformatted, SimpleDocTemplate, Spacer

from tools.lab2.host_fixture import ROOT


def main():
    source = ROOT / "docs" / "lab2-design.md"
    output = ROOT / "docs" / "lab2-design.pdf"
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle("LabBody", fontName="Helvetica", fontSize=10, leading=14,
                              spaceAfter=9, textColor=colors.HexColor("#253440")))
    styles.add(ParagraphStyle("LabCode", fontName="Courier", fontSize=8.3, leading=11,
                              spaceAfter=10, backColor=colors.HexColor("#edf3f5")))
    document = SimpleDocTemplate(str(output), pagesize=A4, leftMargin=48, rightMargin=48,
                                  topMargin=45, bottomMargin=44, title="Bazar.com Lab 2 Design",
                                  author="Bazar.com project")
    content = []
    for index, section in enumerate(source.read_text(encoding="utf-8").split("<!-- pagebreak -->")):
        if index:
            content.append(PageBreak())
        for block in section.strip().split("\n\n"):
            if block.startswith("```"):
                content.append(Preformatted(block.strip().removeprefix("```\n").removesuffix("```"), styles["LabCode"]))
            elif block.startswith("## "):
                content.append(Paragraph(escape(block[3:]), styles["Heading2"]))
            elif block.startswith("# "):
                content.append(Paragraph(escape(block[2:]), styles["Title"]))
            else:
                content.append(Paragraph(escape(" ".join(block.splitlines())), styles["LabBody"]))
        content.append(Spacer(1, 2))

    def footer(canvas, doc):
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#536b78"))
        canvas.drawString(48, 24, "Bazar.com | Lab 2 | 2026-12-11")
        canvas.drawRightString(A4[0] - 48, 24, f"Page {doc.page}")

    document.build(content, onFirstPage=footer, onLaterPages=footer)
    print(output)


if __name__ == "__main__":
    main()
