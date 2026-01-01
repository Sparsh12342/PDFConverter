# pie_charts.py
# WHAT THIS CODE DOES:

"""
Pie-chart style component extraction using PaddleOCR.

This is generic (no hard-coded component names or roles):

- Detects "component lines" that look like:
    A. Coronary Revenue Bonus (40%)
    B: Symplicity Spyral Revenue Bonus (30%)

- For each component, finds the $ amounts that appear in the
  following text blocks (until the next component), and builds
  a markdown table:

    | Component | Percent | Value 1 | Value 2 | ... |

The caller (core.process_single_pdf) can then drop this under a
[Pie Charts] heading per page.
"""

import re
from typing import Dict, List, Any, Optional

import fitz  # PyMuPDF
import numpy as np
from PIL import Image
from paddleocr import PaddleOCR

from common import md_escape


# -------------------------------------------------------------------
# OCR setup (one global instance so we don't re-init for every page)
# -------------------------------------------------------------------

OCR = PaddleOCR(
    lang="en",
    use_angle_cls=True,  # fine for paddleocr 2.7.x
)


# -------------------------------------------------------------------
# Helpers: render page -> image, OCR -> lines
# -------------------------------------------------------------------

def page_to_pil(
    page: fitz.Page,
    crop_box_fraction: Optional[tuple] = (0.0, 0.15, 1.0, 0.85),
) -> Image.Image:
    """
    Render a PyMuPDF page to a PIL image, optionally cropping using
    fractional coordinates (left, top, right, bottom) in [0,1].

    The default crop keeps the middle band (where this document's
    pie+summary lives), but you can tweak it if needed.
    """
    # 2x zoom so small text is more legible to OCR
    mat = fitz.Matrix(2, 2)
    pix = page.get_pixmap(matrix=mat, alpha=False)
    img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)

    if crop_box_fraction is None:
        return img

    w, h = img.size
    left_f, top_f, right_f, bottom_f = crop_box_fraction
    left = int(left_f * w)
    top = int(top_f * h)
    right = int(right_f * w)
    bottom = int(bottom_f * h)
    return img.crop((left, top, right, bottom))


def ocr_page_to_lines(page: fitz.Page) -> List[str]:
    """
    Run PaddleOCR on a rendered/cropped page and return a list of text
    lines in reading order.
    """
    img = page_to_pil(page)
    img_np = np.array(img)

    result = OCR.ocr(img_np)
    if not result:
        return []

    lines: List[str] = []
    for box, (text, conf) in result[0]:
        if not text:
            continue
        t = text.strip()
        if t:
            lines.append(t)
    return lines


# -------------------------------------------------------------------
# Text parsing: components & values (generic, no hard-coded names)
# -------------------------------------------------------------------

MONEY_RE = re.compile(r"\$[\d,]+")
PERCENT_RE = re.compile(r"\(?(\d+)%\)?")
# e.g. "A. Coronary Revenue Bonus (40%)", "B: Something"
COMPONENT_RE = re.compile(r"^\s*([A-Z])\s*[\.:]\s*(.+)")


def normalize_money(s: str) -> str:
    """From '$26,300' -> '26300' (numeric string)"""
    match = MONEY_RE.search(s)
    if not match:
        return ""
    return match.group(0).replace("$", "").replace(",", "")


def find_components(lines: List[str]) -> List[Dict[str, Any]]:
    """
    Detect component lines generically using patterns, not names:

      - Line starts with 'A.' / 'B:' / 'C.' etc
      - May contain a % like '(40%)' or '30%'

    Returns:
        [
          {"index": int, "label": "A. ... (40%)", "percent": "40%"},
          ...
        ]
    """
    components: List[Dict[str, Any]] = []
    for i, line in enumerate(lines):
        if not COMPONENT_RE.match(line):
            continue
        p_match = PERCENT_RE.search(line)
        percent = p_match.group(1) + "%" if p_match else ""
        components.append(
            {
                "index": i,
                "label": line.strip(),
                "percent": percent,
            }
        )
    return components


def extract_values_for_component(
    lines: List[str], start_idx: int, end_idx: int
) -> List[str]:
    """
    From lines (start_idx, end_idx), collect all monetary values in order.
    No assumption on count; returns however many $xx,xxx it finds.
    """
    amounts: List[str] = []
    for j in range(start_idx + 1, end_idx):
        matches = MONEY_RE.findall(lines[j])
        for m in matches:
            amounts.append(m)
    return amounts


def extract_rows_from_lines(lines: List[str]) -> List[Dict[str, Any]]:
    """
    High-level extraction for a single page:

      1) Find all components (A., B., C., etc).
      2) For each component, grab the money values between it and the next component.
    """
    components = find_components(lines)
    if not components:
        return []

    rows: List[Dict[str, Any]] = []

    for idx, comp in enumerate(components):
        start_idx = comp["index"]
        if idx + 1 < len(components):
            end_idx = components[idx + 1]["index"]
        else:
            end_idx = len(lines)

        values = extract_values_for_component(lines, start_idx, end_idx)
        rows.append(
            {
                "Component": comp["label"],
                "Percent": comp["percent"],
                "values": values,
            }
        )

    return rows


def build_markdown_table(rows: List[Dict[str, Any]]) -> str:
    """
    Build a markdown table:

        | Component | Percent | Value 1 | Value 2 | ... |
    """
    if not rows:
        return ""

    max_values = max((len(r["values"]) for r in rows), default=0)
    value_cols = [f"Value {i + 1}" for i in range(max_values)]

    headers = ["Component", "Percent"] + value_cols
    md_lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
    ]

    for row in rows:
        cells = [
            md_escape(row.get("Component", "")),
            md_escape(row.get("Percent", "")),
        ]
        for i in range(max_values):
            val = row["values"][i] if i < len(row["values"]) else ""
            cells.append(md_escape(val))
        md_lines.append("| " + " | ".join(cells) + " |")

    # Optional total row (sum each value column numerically)
    totals = [0] * max_values
    for row in rows:
        for i, val in enumerate(row["values"]):
            if i >= max_values:
                break
            norm = normalize_money(val)
            if norm:
                totals[i] += int(norm)

    if max_values > 0:
        total_cells = ["Total (sum)", ""]
        for t in totals:
            total_cells.append(f"${t:,}" if t else "")
        md_lines.append("| " + " | ".join(total_cells) + " |")

    return "\n".join(md_lines)


# -------------------------------------------------------------------
# Public entrypoint used by core.process_single_pdf
# -------------------------------------------------------------------

def extract_pie_charts_with_paddleocr(pdf_path: str) -> Dict[int, str]:
    """
    Scan the PDF with PyMuPDF + PaddleOCR and return any pages that
    look like they contain A./B./C.-style components with $ values.

    Returns:
        {
          5: "| Component | Percent | Value 1 | ... | ...",
          9: "...",
          ...
        }

    Keys are 1-based page numbers, to match the rest of core.py's
    page indexing when writing output.
    """
    page_markdown: Dict[int, str] = {}

    doc = fitz.open(pdf_path)
    try:
        for page_index in range(len(doc)):
            page = doc[page_index]
            lines = ocr_page_to_lines(page)
            if not lines:
                continue

            rows = extract_rows_from_lines(lines)
            if not rows:
                continue

            md = build_markdown_table(rows)
            if md.strip():
                page_number = page_index + 1  # 1-based
                page_markdown[page_number] = md
    finally:
        doc.close()

    return page_markdown
