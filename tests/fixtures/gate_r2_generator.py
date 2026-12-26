"""Synthetic PDF fixture builders for GATEA-R2 (AT-11 unseen layouts & AT-12 typed conditions)."""

from __future__ import annotations

from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.pdfgen import canvas
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def build_unruled_table_pdf(
    output_path: Path,
    title: str,
    caption: str,
    col_x: list[float],
    rows: list[list[str]],
    intro_line: str = "",
) -> Path:
    """Create a PDF with a purely whitespace-aligned (unruled) table using Canvas."""
    c = canvas.Canvas(str(output_path), pagesize=letter)
    c.setTitle(title)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(72, 740, title)

    y = 710
    if intro_line:
        c.setFont("Helvetica", 10)
        c.drawString(72, y, intro_line)
        y -= 24

    c.setFont("Helvetica-Bold", 11)
    c.drawString(72, y, caption)
    y -= 20

    c.setFont("Helvetica", 10)
    for row in rows:
        for idx, val in enumerate(row):
            if val:
                c.drawString(col_x[idx], y, val)
        y -= 16

    c.save()
    return output_path


def build_partially_ruled_table_pdf(
    output_path: Path,
    title: str,
    caption: str,
    rows: list[list[str]],
    header_row_count: int = 1,
    row_rules: bool = True,
) -> Path:
    """Create a partially ruled PDF table with horizontal rules only (no vertical lines)."""
    styles = getSampleStyleSheet()
    doc = SimpleDocTemplate(str(output_path), pagesize=letter, title=title)
    story = [
        Paragraph(title, styles["Title"]),
        Spacer(1, 12),
        Paragraph(caption, styles["Heading3"]),
    ]
    align_mode = "LEFT" if row_rules else "CENTER"
    n_cols = len(rows[0]) if rows else 1
    col_widths = [95] * n_cols
    tbl = Table(rows, colWidths=col_widths)
    style_cmds = [
        ("LINEABOVE", (0, 0), (-1, 0), 1.0, colors.black),
        ("LINEBELOW", (0, header_row_count - 1), (-1, header_row_count - 1), 0.75, colors.black),
        ("LINEBELOW", (0, -1), (-1, -1), 1.0, colors.black),
        ("ALIGN", (0, 0), (-1, -1), align_mode),
    ]
    if row_rules:
        for r_idx in range(header_row_count, len(rows) - 1):
            style_cmds.append(("LINEBELOW", (0, r_idx), (-1, r_idx), 0.4, colors.black))
    tbl.setStyle(TableStyle(style_cmds))
    story.append(tbl)
    doc.build(story)
    return output_path


def build_cross_page_table_pdf(
    output_path: Path,
    title: str,
    caption_p1: str,
    caption_p2: str | None,
    headers: list[str],
    rows_p1: list[list[str]],
    rows_p2: list[list[str]],
    repeat_header_on_p2: bool = True,
) -> Path:
    """Create a 2-page PDF where a single logical table spans across page 1 and page 2."""
    styles = getSampleStyleSheet()
    doc = SimpleDocTemplate(str(output_path), pagesize=letter, title=title)
    story = [
        Paragraph(title, styles["Title"]),
        Spacer(1, 12),
        Paragraph(caption_p1, styles["Heading3"]),
    ]
    t1 = Table([headers] + rows_p1)
    t1.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.75, colors.black)]))
    story.append(t1)
    story.append(PageBreak())

    if caption_p2:
        story.append(Paragraph(caption_p2, styles["Heading3"]))
    p2_data = ([headers] + rows_p2) if repeat_header_on_p2 else rows_p2
    t2 = Table(p2_data)
    t2.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.75, colors.black)]))
    story.append(t2)
    doc.build(story)
    return output_path


def build_unparseable_caption_pdf(output_path: Path, title: str, caption: str) -> Path:
    """Create a PDF with a Table N caption followed only by non-tabular prose."""
    styles = getSampleStyleSheet()
    doc = SimpleDocTemplate(str(output_path), pagesize=letter, title=title)
    story = [
        Paragraph(title, styles["Title"]),
        Spacer(1, 12),
        Paragraph(caption, styles["Heading3"]),
        Paragraph(
            "The experimental telemetry archive for this operating series was omitted from the appendix.",
            styles["Normal"],
        ),
    ]
    doc.build(story)
    return output_path


def build_section_scoped_pdf(
    output_path: Path,
    title: str,
    sections: list[tuple[str, str, list[str], list[list[str]]]],
) -> Path:
    """Create a PDF with distinct numbered/Roman section headings governing separate tables."""
    c = canvas.Canvas(str(output_path), pagesize=letter)
    c.setTitle(title)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(72, 750, title)

    y = 715
    col_x = [72, 180, 290]
    for sec_heading, caption, headers, data_rows in sections:
        c.setFont("Helvetica-Bold", 11)
        c.drawString(72, y, sec_heading)
        y -= 20
        c.setFont("Helvetica-Bold", 10)
        c.drawString(72, y, caption)
        y -= 18
        c.setFont("Helvetica", 10)
        for row in [headers] + data_rows:
            for idx, val in enumerate(row):
                c.drawString(col_x[idx], y, val)
            y -= 16
        y -= 18
    c.save()
    return output_path
