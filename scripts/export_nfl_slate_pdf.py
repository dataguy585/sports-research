import argparse
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import (
    CondPageBreak,
    KeepTogether,
    Paragraph,
    Preformatted,
    SimpleDocTemplate,
    Spacer,
)


ET = ZoneInfo("America/New_York")


def get_slate(run_id: int) -> str:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "reports.nfl_slate",
            "--run",
            str(run_id),
        ],
        text=True,
        capture_output=True,
    )

    if result.returncode != 0:
        if result.stdout:
            print(result.stdout, end="")
        if result.stderr:
            print(result.stderr, end="", file=sys.stderr)
        raise SystemExit(result.returncode)

    if result.stderr:
        print(result.stderr, end="", file=sys.stderr)

    return result.stdout


def add_page_number(canvas, doc):
    canvas.saveState()

    canvas.setFont("Helvetica", 8)
    canvas.setFillColor(colors.HexColor("#666666"))

    canvas.drawString(
        0.55 * inch,
        0.35 * inch,
        "MarketEdge Lab • NFL Research",
    )

    canvas.drawRightString(
        8.0 * inch,
        0.35 * inch,
        f"Page {doc.page}",
    )

    canvas.restoreState()


# Lines that start a block which should stay together on one page.
BLOCK_START = re.compile(
    r"^(INJURY CONTEXT|GAME INFO|PLAYERS AND|EFFICIENCY CONTEXT|WEATHER|BEST AVAILABLE|"
    r"FAIR MONEYLINE|MARKET |LINE MOVEMENT|NFL-ELO|\d+\. )"
)
# Of those, the ones that are labels and get bold type.
LABEL = re.compile(r"^[A-Z]")


def is_rule(line, character):
    return line.startswith(character * 10) and not line.strip(character)


def report_flowables(text, heading_style, game_style, body_style):
    """Lay out the text report, printing each heading exactly once."""
    bold_style = ParagraphStyle(
        "SlateBold", parent=body_style, fontName="Courier-Bold"
    )
    warning_style = ParagraphStyle(
        "SlateWarning",
        parent=bold_style,
        textColor=colors.HexColor("#b00020"),
    )

    story = []
    block = []

    def flush():
        while block and not block[-1][0].strip():
            block.pop()

        if not block:
            return

        pieces = []
        plain = []

        def flush_plain():
            if plain:
                pieces.append(
                    Preformatted(
                        "\n".join(plain), body_style, maxLineLength=98
                    )
                )
                plain.clear()

        for line, style in block:
            if style is None:
                plain.append(line)
            else:
                flush_plain()
                pieces.append(
                    Preformatted(line, style, maxLineLength=98)
                )

        flush_plain()
        story.append(KeepTogether(pieces))
        story.append(Spacer(1, body_style.leading * 0.8))
        block.clear()

    lines = text.splitlines()
    index = 0

    while index < len(lines):
        line = lines[index]
        following = lines[index + 1] if index + 1 < len(lines) else ""

        if is_rule(line, "="):
            closing = lines[index + 2] if index + 2 < len(lines) else ""

            if is_rule(closing, "="):
                flush()
                # The title page already names the report.
                if "SLATE REPORT" not in following:
                    story.append(CondPageBreak(1.5 * inch))
                    story.append(
                        Paragraph(escape(following), heading_style)
                    )
                index += 3
                continue

            index += 1
            continue

        if is_rule(line, "-") and following.startswith("#"):
            flush()
            story.append(CondPageBreak(2.5 * inch))
            story.append(Paragraph(escape(following), game_style))
            index += 2
            continue

        if BLOCK_START.match(line):
            flush()

        if "QB CHANGE:" in line or "QB INJURY:" in line:
            block.append((line, warning_style))
        elif BLOCK_START.match(line) and LABEL.match(line):
            block.append((line, bold_style))
        elif line.strip() or block:
            block.append((line, None))

        index += 1

    flush()

    return story


def main():
    parser = argparse.ArgumentParser(
        description="Export a MarketEdge NFL slate report to PDF."
    )
    parser.add_argument(
        "--run",
        type=int,
        required=True,
        help="NFL collection run ID",
    )
    parser.add_argument(
        "--output",
        help="Optional output PDF path",
    )
    args = parser.parse_args()

    print(f"Building NFL slate for run {args.run}...")

    slate = get_slate(args.run)

    output_dir = Path("reports/output")
    output_dir.mkdir(parents=True, exist_ok=True)

    if args.output:
        output_path = Path(args.output)
    else:
        output_path = (
            output_dir
            / f"MarketEdge_NFL_Run{args.run}.pdf"
        )

    generated = datetime.now(ET)

    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=letter,
        rightMargin=0.45 * inch,
        leftMargin=0.45 * inch,
        topMargin=0.55 * inch,
        bottomMargin=0.55 * inch,
        title=f"MarketEdge NFL Run {args.run}",
        author="MarketEdge Lab",
        subject="NFL market and model research slate",
    )

    styles = getSampleStyleSheet()

    title_style = ParagraphStyle(
        "MarketEdgeTitle",
        parent=styles["Title"],
        fontName="Helvetica-Bold",
        fontSize=22,
        leading=26,
        alignment=TA_CENTER,
        spaceAfter=8,
        textColor=colors.HexColor("#111111"),
    )

    subtitle_style = ParagraphStyle(
        "MarketEdgeSubtitle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=10,
        leading=14,
        alignment=TA_CENTER,
        textColor=colors.HexColor("#555555"),
        spaceAfter=16,
    )

    section_style = ParagraphStyle(
        "SectionHeader",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=12,
        leading=15,
        spaceBefore=6,
        spaceAfter=6,
        textColor=colors.HexColor("#111111"),
    )

    game_style = ParagraphStyle(
        "GameHeader",
        parent=section_style,
        fontSize=13,
        leading=16,
        spaceBefore=10,
        borderPadding=(3, 4, 3, 4),
        backColor=colors.HexColor("#e8eef5"),
        spaceAfter=10,
    )

    mono_style = ParagraphStyle(
        "SlateMono",
        fontName="Courier",
        fontSize=9,
        leading=11,
        textColor=colors.HexColor("#000000"),
    )

    story = []

    story.append(
        Paragraph(
            "MarketEdge Lab",
            title_style,
        )
    )

    story.append(
        Paragraph(
            f"NFL Research Slate • Collection Run {args.run}",
            subtitle_style,
        )
    )

    story.append(
        Paragraph(
            (
                f"Generated {generated.strftime('%A, %B %d, %Y at %I:%M:%S %p %Z')}"
                "<br/>"
                "Prospective market/model research • Not a prediction guarantee"
            ),
            subtitle_style,
        )
    )

    story.append(Spacer(1, 0.08 * inch))

    story.extend(
        report_flowables(slate, section_style, game_style, mono_style)
    )

    doc.build(
        story,
        onFirstPage=add_page_number,
        onLaterPages=add_page_number,
    )

    txt_path = output_path.with_suffix(".txt")
    txt_path.write_text(slate)

    print()
    print("MarketEdge export complete.")
    print(f"PDF : {output_path}")
    print(f"Text: {txt_path}")


if __name__ == "__main__":
    main()
