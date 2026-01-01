# measures_graphics.py
# =============================================================================
# HIGH-LEVEL WALKTHROUGH (HOW THE PIECES FIT TOGETHER)
# =============================================================================
# This module extracts “Compensation Measures” (A–E) and certain Monthly
# Attainment tables from PDFs using PyMuPDF (fitz). It supports two main
# families of layouts:
#
#   1) TEXT-BASED A–E MEASURE PAGES (non-graphic)
#      - parse_measure_sections(page_text):
#          Parses A–E sections from plain extracted page text, but ONLY when
#          the page contains DM/Sr “paired money” lines like "$46,000 | $51,000".
#          (This is the signature that it’s a true DM/Sr measures page.)
#
#   2) GRAPHIC DONUT-STYLE A–E MEASURE PAGES (graphic)
#      - extract_graphic_measures_with_pymupdf(pdf_path):
#          Uses PyMuPDF blocks, focuses on top-of-page text (where donut labels
#          and amounts tend to be) and delegates to:
#      - parse_graphic_measures_from_lines(lines):
#          Given top-of-page lines, finds A–E labels and assigns nearest $ amount.
#
#   3) MONTHLY ATTAINMENT PAGES (YTD Quota Attainment / Monthly Earnings)
#      - extract_monthly_attainment_with_pymupdf(pdf_path):
#          Scans each page’s blocks and tries to parse the monthly attainment
#          table + over-quota mini-table by delegating to:
#      - _parse_monthly_attainment_table_from_blocks(blocks):
#          Core block-based parser for that specific layout.
#
#   4) MARKDOWN OUTPUT
#      - build_measure_markdown(measures_list, earnings, payout):
#          Converts extracted measures into a markdown table used downstream.
#
# How this module is used by the “tables” orchestrator:
#   - tables_and_sections.py calls:
#       * parse_measure_sections(page_text) for text-based A–E pages
#       * extract_graphic_measures_with_pymupdf(pdf_path) for donut pages
#       * extract_monthly_attainment_with_pymupdf(pdf_path) for monthly tables
#     and then uses build_measure_markdown(...) to render results.
#
# =============================================================================
# NOTES / GOTCHAS
# =============================================================================
# - PyMuPDF gives text as “blocks” with coordinates; we leverage that to:
#   - isolate top-of-page content for donut pages
#   - parse column-like structures for monthly attainment tables
# - We use GRAPHIC_TOP_ZONE_RATIO (from common) as a heuristic boundary:
#   only text above that cutoff is considered “top-of-page”.
# - md_escape() is used to safely place extracted strings into markdown tables.
# =============================================================================

import re
from typing import List, Dict

import fitz  # PyMuPDF

from common import GRAPHIC_TOP_ZONE_RATIO, md_escape


# =============================================================================
# SECTION 1: TEXT-BASED A–E MEASURE PARSER (NON-GRAPHIC PAGES)
# =============================================================================
# This parser runs on plain page text (string) and is meant for “true” A–E
# pages where each measure has “How it works” lines and a DM/Sr YTD example.
#
# IMPORTANT: It refuses to treat a page as a measures page unless it finds
# at least one DM/Sr “paired money” line containing both "$" and "|",
# e.g. "$46,000 | $51,000".
# =============================================================================

def parse_measure_sections(page_text: str):
    """
    Parse true A–E measure pages that have DM/Sr-style YTD money lines.

    We ONLY treat a page as a 'measure' page if it has at least one
    line containing both '$' and '|' (e.g. '$46,000 | $51,000').
    Graphic donut pages are handled via PyMuPDF and not here.

    Returns:
        (measures_list, earnings, payout) OR None

    measures_list is a list of dicts like:
        {
          "tag": "A.",
          "measure": "A. Some Measure Name",
          "how": "multi-line description...",
          "ytd": "$46,000 | $51,000"
        }

    earnings/payout are optional single lines captured if present on the page.
    """
    # Split into cleaned lines for easy scanning
    lines = [l.strip() for l in page_text.splitlines() if l.strip()]

    # -------------------------------------------------------------------------
    # 1) Identify A–E measure tags and where they appear in the page
    # -------------------------------------------------------------------------
    tag_positions = []
    for i, l in enumerate(lines):
        # Match "A." through "E." at line start
        m = re.match(r"^([A-E]\.)\s*(.*)", l)
        if m:
            # store: (line_index, tag, remainder_of_line)
            tag_positions.append((i, m.group(1), m.group(2).strip()))

    # If we don’t see any A–E tags, this isn’t a measure page
    if not tag_positions:
        return None

    # -------------------------------------------------------------------------
    # 2) Confirm it’s a DM/Sr measures page by finding paired money lines
    # -------------------------------------------------------------------------
    # Paired money lines look like: "$46,000 | $51,000"
    pair_money_idx = [i for i, l in enumerate(lines) if "$" in l and "|" in l]
    if not pair_money_idx:
        # No paired money lines => not the DM/Sr measures page
        return None

    # Track which money lines we’ve already assigned to a measure (avoid reuse)
    used_money_idx = set()

    def find_nearest_pair_money(idx: int) -> str:
        # For a measure label at line idx, find the closest "$ ... | ..." line
        best_j = None
        best_dist = None
        for j in pair_money_idx:
            if j in used_money_idx:
                continue
            d = abs(j - idx)
            if best_j is None or d < best_dist:
                best_j, best_dist = j, d
        if best_j is not None:
            used_money_idx.add(best_j)
            return lines[best_j]
        return ""

    measures_list = []

    # -------------------------------------------------------------------------
    # 3) For each measure tag, gather:
    #    - measure label (the line itself)
    #    - nearest paired money line (YTD example)
    #    - how-it-works lines between this tag and the next tag
    # -------------------------------------------------------------------------
    for k, (idx, tag, _) in enumerate(tag_positions):
        next_idx = tag_positions[k + 1][0] if k + 1 < len(tag_positions) else len(lines)

        measure_label = lines[idx]
        ytd_value = find_nearest_pair_money(idx)

        how_lines = []
        for j in range(idx + 1, next_idx):
            l = lines[j]
            # Any paired money line belongs in the YTD column, not “How it works”
            if "$" in l and "|" in l:
                continue
            how_lines.append(l)

        measures_list.append({
            "tag": tag,
            "measure": measure_label,
            "how": "\n".join(how_lines).strip(),
            "ytd": ytd_value,
        })

    # -------------------------------------------------------------------------
    # 4) Optional: capture summary-ish “Quarterly Earnings” / “Payout” lines
    # -------------------------------------------------------------------------
    earnings = None
    payout = None
    for l in lines:
        low = l.lower()
        if "quarterly earnings" in low and earnings is None:
            earnings = l
        if "payout" in low and payout is None:
            payout = l

    return measures_list, earnings, payout


# =============================================================================
# SECTION 2: GRAPHIC DONUT-STYLE MEASURE PARSING (TOP-OF-PAGE HEURISTIC)
# =============================================================================
# Donut-style pages often have the measure labels (A–E) and amounts printed
# near the top, sometimes without the rich “How it works” paragraphs.
#
# The approach:
#   - Pull top-of-page lines using PyMuPDF block coordinates (extract function below)
#   - In those lines:
#       * find A–E labels
#       * find amount lines like "$12,000" (or "Varies...")
#       * assign each A–E label the nearest amount line (by line distance)
# =============================================================================

def parse_graphic_measures_from_lines(lines: List[str]):
    """
    Given top-of-page lines from a donut-style summary page, extract
    A–E measures and their amounts based on nearest amount lines.

    Returns:
        measures_list (same shape as parse_measure_sections) OR None
    """
    # -------------------------------------------------------------------------
    # 1) Identify “amount-like” lines (pure $ amounts or "Varies..." lines)
    # -------------------------------------------------------------------------
    amount_idxs = []
    for i, l in enumerate(lines):
        s = l.strip()
        # Match "$12,345" exactly
        if re.fullmatch(r"\$[\d,]+", s):
            amount_idxs.append(i)
        # Some plans use “Varies...” instead of a fixed amount
        elif s.lower().startswith("varies"):
            amount_idxs.append(i)

    # -------------------------------------------------------------------------
    # 2) Identify A–E measure tag lines
    # -------------------------------------------------------------------------
    tag_positions = []
    for i, l in enumerate(lines):
        m = re.match(r"^([A-E]\.)\s*(.*)", l)
        if m:
            tag_positions.append((i, m.group(1), m.group(2).strip()))

    # Must have at least some tags AND some amount lines
    if not tag_positions or not amount_idxs:
        return None

    measures = []
    used_amounts = set()

    def nearest_amount(idx: int) -> str:
        # For a given tag position, pick the closest unassigned amount line
        best_j = None
        best_dist = None
        for j in amount_idxs:
            if j in used_amounts:
                continue
            d = abs(j - idx)
            if best_j is None or d < best_dist:
                best_j, best_dist = j, d
        if best_j is not None:
            used_amounts.add(best_j)
            return lines[best_j].strip()
        return ""

    # -------------------------------------------------------------------------
    # 3) Build measure labels by collecting text between this tag and next tag,
    #    then attach nearest amount.
    # -------------------------------------------------------------------------
    for k, (idx, tag, rest) in enumerate(tag_positions):
        next_idx = tag_positions[k + 1][0] if k + 1 < len(tag_positions) else len(lines)

        # Collect lines belonging to this measure label section
        parts = [rest] if rest else []
        j = idx + 1
        while j < next_idx:
            # Defensive stop if another A–E tag is detected
            if re.match(r"^[A-E]\.", lines[j]):
                break
            parts.append(lines[j].strip())
            j += 1

        label = f"{tag} {' '.join(parts).strip()}".strip()
        amount = nearest_amount(idx)

        measures.append({
            "tag": tag,
            "measure": label,
            "how": "",         # donut pages usually don’t have “how” text in top area
            "ytd": amount,     # use nearest amount as the “YTD Example” field
        })

    # Require at least 2 measures for confidence (avoid false positives)
    if len(measures) < 2:
        return None

    return measures


def extract_graphic_measures_with_pymupdf(pdf_path: str) -> Dict[int, List[Dict[str, str]]]:
    """
    Scan the PDF using PyMuPDF and extract donut-style measure pages.

    Strategy:
      - For each page:
          * compute top-of-page cutoff using GRAPHIC_TOP_ZONE_RATIO
          * read text blocks and keep only blocks fully above that cutoff
          * split those blocks into individual lines
          * parse those lines with parse_graphic_measures_from_lines()

    Returns:
        {
          page_number (1-based): measures_list,
          ...
        }
    """
    page_measures: Dict[int, List[Dict[str, str]]] = {}

    doc = fitz.open(pdf_path)
    try:
        for page_index in range(len(doc)):
            page = doc[page_index]
            height = page.rect.height
            top_cutoff = height * GRAPHIC_TOP_ZONE_RATIO

            # "blocks" includes positional info plus text
            blocks = page.get_text("blocks")

            # Collect only the text that appears in the top zone
            top_lines: List[str] = []
            for b in blocks:
                x0, y0, x1, y1, text = b[:5]
                if y1 <= top_cutoff:
                    for ln in text.splitlines():
                        ln = ln.strip()
                        if ln:
                            top_lines.append(ln)

            if not top_lines:
                continue

            measures = parse_graphic_measures_from_lines(top_lines)
            if measures:
                # Store using 1-based page numbering (consistent with other modules)
                page_measures[page_index + 1] = measures
    finally:
        doc.close()

    return page_measures


# =============================================================================
# SECTION 3: MONTHLY ATTAINMENT TABLE EXTRACTION (BLOCK-BASED)
# =============================================================================
# This handles pages that look like:
#
#   YTD Quota Attainment | Monthly Earnings (Percent of YTD Target)
#   ≤75%          0%
#   75% to 80%    +8% per 1% quota attainment
#   ...
#   >100%         Commission on revenue over quota*
#
# plus a mini over-quota block:
#   *Over-Quota Quarterly Commission Rates
#   Q1 Q2 Q3 Q4
#   2.75% 5.5% 8.25% 11%
#
# The key difference vs. text-line parsing:
#   - We use PyMuPDF “blocks” and their coordinates to keep structure.
# =============================================================================

def _parse_monthly_attainment_table_from_blocks(blocks):
    """
    Parse PyMuPDF text blocks for pages that have:
      - a monthly attainment table
      - and optionally an over-quota mini table

    Returns:
        (attainment_vals, earnings_vals, over_headers, over_rates)
        OR None if the layout doesn't match.

    Expected output lists are aligned by index:
        attainment_vals[i] corresponds to earnings_vals[i]
    """
    # Sort blocks top-to-bottom then left-to-right so we read in a natural order
    blocks = sorted(blocks, key=lambda b: (b[1], b[0]))

    # -------------------------------------------------------------------------
    # 1) Find the header block for the monthly attainment table
    # -------------------------------------------------------------------------
    header_idx = None
    for i, b in enumerate(blocks):
        low = b[4].lower()
        if "attainment" in low and "monthly earnings" in low:
            header_idx = i
            break

    if header_idx is None:
        return None

    attainment_vals: List[str] = []
    earnings_vals: List[str] = []

    # -------------------------------------------------------------------------
    # 2) Read subsequent blocks as rows until we hit over-quota section
    # -------------------------------------------------------------------------
    i = header_idx + 1
    while i < len(blocks):
        text = blocks[i][4].strip()
        low = text.lower()

        if not text:
            i += 1
            continue

        # Stop when the over-quota block begins (different sub-section)
        if "over-quota quarterly commission rates" in low:
            break

        # Skip tiny numeric bullets like "1", "2", "3", "4" (common extraction artifacts)
        if text.isdigit() and "\n" not in text and len(text) <= 2:
            i += 1
            continue

        # Treat each block as multi-line: first line is attainment, remaining form earnings text
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if len(lines) >= 2:
            att = lines[0]
            earn = " ".join(lines[1:])

            # Require that the attainment looks like a % or comparator range
            if "%" in att or any(sym in att for sym in ("<", ">", "≤", "≥")):
                attainment_vals.append(att)
                earnings_vals.append(earn)

        i += 1

    # -------------------------------------------------------------------------
    # 3) Parse optional Over-Quota mini table (Q1..Q4 + rate row)
    # -------------------------------------------------------------------------
    over_headers: List[str] = []
    over_rates: List[str] = []

    oq_idx = None
    for j in range(i, len(blocks)):
        if "over-quota quarterly commission rates" in blocks[j][4].lower():
            oq_idx = j
            break

    if oq_idx is not None:
        # 3a) Headers: find next non-empty block and pull "Q*" lines
        k = oq_idx + 1
        while k < len(blocks) and not blocks[k][4].strip():
            k += 1
        if k < len(blocks):
            hdr_lines = [ln.strip() for ln in blocks[k][4].splitlines() if ln.strip()]
            over_headers = [ln for ln in hdr_lines if ln.upper().startswith("Q")]

        # 3b) Rates: find first subsequent block containing "%"
        r_idx = None
        for m in range(k + 1, len(blocks)):
            if "%" in blocks[m][4]:
                r_idx = m
                break
        if r_idx is not None:
            rate_lines = [ln.strip() for ln in blocks[r_idx][4].splitlines() if ln.strip()]
            over_rates = [ln for ln in rate_lines if "%" in ln]

            # Keep rates aligned to headers length
            if len(over_rates) > len(over_headers):
                over_rates = over_rates[:len(over_headers)]

    # If we didn’t get any rows, treat as “not a monthly attainment page”
    if not attainment_vals or not earnings_vals:
        return None

    return attainment_vals, earnings_vals, over_headers, over_rates


def extract_monthly_attainment_with_pymupdf(pdf_path: str) -> Dict[int, Dict[str, List[str]]]:
    """
    Scan the PDF with PyMuPDF and extract pages that match the monthly attainment layout.

    Returns:
        {
          page_number: {
            "attainment": [...],
            "earnings": [...],
            "over_headers": [...],
            "over_rates": [...],
          },
          ...
        }
    """
    results: Dict[int, Dict[str, List[str]]] = {}

    doc = fitz.open(pdf_path)
    try:
        for page_index in range(len(doc)):
            page = doc[page_index]
            blocks = page.get_text("blocks")

            parsed = _parse_monthly_attainment_table_from_blocks(blocks)
            if not parsed:
                continue

            attainment_vals, earnings_vals, over_headers, over_rates = parsed
            results[page_index + 1] = {
                "attainment": attainment_vals,
                "earnings": earnings_vals,
                "over_headers": over_headers,
                "over_rates": over_rates,
            }
    finally:
        doc.close()

    return results


# =============================================================================
# SECTION 4: MARKDOWN BUILDER FOR MEASURES
# =============================================================================
# This function turns a list of extracted measures into a standardized markdown
# table used elsewhere (tables_and_sections.py will embed this into per-page output).
# =============================================================================

def build_measure_markdown(measures_list, earnings, payout):
    # Build a markdown summary table for A–E measures
    lines = []
    lines.append("[Compensation Measures (A–E)]")
    lines.append("| Measure | How It Works | YTD Example |")
    lines.append("| --- | --- | --- |")

    # Each measure dict is expected to have:
    #   measure: label string
    #   how: description text (may be empty on graphic pages)
    #   ytd: example amount text (or “Varies”)
    for m in measures_list:
        measure = md_escape(m.get("measure", ""))
        how = md_escape(m.get("how", ""))
        ytd = md_escape(m.get("ytd", ""))
        lines.append(f"| {measure} | {how} | {ytd} |")

    # Append optional summary rows if present on the page
    if earnings:
        lines.append(f"| Quarterly Earnings | Combine earnings from all measures | {md_escape(earnings)} |")
    if payout:
        lines.append(f"| Quarterly Payout | Subtract draw payments from quarterly earnings | {md_escape(payout)} |")

    return "\n".join(lines)
