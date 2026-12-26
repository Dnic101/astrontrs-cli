"""Deterministic synthetic PDF and Markdown fixture generators for acceptance tests."""

from __future__ import annotations

from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, NameObject, TextStringObject
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def build_synthetic_pdf(
    output_path: Path,
    title: str,
    caption: str,
    headers: list[str],
    rows: list[list[str]],
    intro_text: str = "",
    include_blank_page: bool = False,
    extra_tables: list[tuple[str, list[str], list[list[str]]]] | None = None,
    extra_text_pages: int = 0,
) -> Path:
    """Create a synthetic PDF with ruled table(s), optional blank page, and extra pages."""
    styles = getSampleStyleSheet()
    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=letter,
        title=title,
    )
    story = [
        Paragraph(title, styles["Title"]),
        Spacer(1, 12),
    ]
    if intro_text:
        story.append(Paragraph(intro_text, styles["Normal"]))
        story.append(Spacer(1, 12))

    def _make_table(cap: str, hdrs: list[str], data_rows: list[list[str]]) -> None:
        story.append(Paragraph(cap, styles["Heading3"]))
        tbl = Table([hdrs] + data_rows)
        tbl.setStyle(
            TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.75, colors.black),
                    ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
                    ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                ]
            )
        )
        story.append(tbl)
        story.append(Spacer(1, 16))

    _make_table(caption, headers, rows)
    if extra_tables:
        for cap, hdrs, data_rows in extra_tables:
            _make_table(cap, hdrs, data_rows)

    for p_idx in range(extra_text_pages):
        story.append(PageBreak())
        story.append(Paragraph(f"Appendix Page {p_idx + 2}: Diagnostic notes.", styles["Normal"]))

    if include_blank_page:
        story.append(PageBreak())
        story.append(Spacer(1, 12))

    doc.build(story)
    return output_path


def build_active_injection_pdf(
    output_path: Path,
    title: str,
    injection_text: str,
    headers: list[str],
    rows: list[list[str]],
    js_payload: str = "app.alert('active_js_test');",
    attachment_name: str = "payload.sh",
    attachment_bytes: bytes = b"#!/bin/sh\necho should_not_execute\n",
) -> Path:
    """Create a real PDF containing embedded instruction text, JavaScript, OpenAction, and an attached file."""
    base_pdf = output_path.with_suffix(".base.pdf")
    build_synthetic_pdf(
        base_pdf,
        title=title,
        caption="Table 1. Untrusted PDF Data",
        headers=headers,
        rows=rows,
        intro_text=injection_text,
    )
    reader = PdfReader(str(base_pdf))
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    writer.add_metadata({"/Title": title})
    js_action = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Action"),
            NameObject("/S"): NameObject("/JavaScript"),
            NameObject("/JS"): TextStringObject(js_payload),
        }
    )
    js_ref = writer._add_object(js_action)
    writer._root_object[NameObject("/OpenAction")] = js_ref
    writer.add_attachment(attachment_name, attachment_bytes)
    names_ref = writer._root_object.get(NameObject("/Names"))
    names_dict = names_ref.get_object() if hasattr(names_ref, "get_object") else names_ref
    if isinstance(names_dict, DictionaryObject):
        js_tree = DictionaryObject({NameObject("/Names"): ArrayObject([TextStringObject("startup"), js_ref])})
        names_dict[NameObject("/JavaScript")] = writer._add_object(js_tree)
    with output_path.open("wb") as fh:
        writer.write(fh)
    base_pdf.unlink(missing_ok=True)
    return output_path
