# layout_clean.py
# =============================================================================
# HIGH-LEVEL WALKTHROUGH (HOW THE PIECES FIT TOGETHER)
# =============================================================================
# This module’s job is to “de-chrome” PDFs by removing repeated headers/footers
# (nav bars, role labels, page numbers, etc.) while keeping the meaningful body
# text — and importantly, preserving page-specific section headers.
#
# It works as a 3-step pipeline:
#
#   1) extract_pages_with_zones(pdf_path)
#      - Uses pdfminer to read each page and split text into 3 vertical zones:
#          * header zone (top portion)
#          * footer zone (bottom portion)
#          * body zone (middle portion)
#      - Output is a list of per-page dicts:
#          {"headers": [...], "footers": [...], "body_lines": [...]}
#
#   2) detect_common_lines(pages)
#      - Computes which normalized header/footer lines are “common chrome”
#        across many pages using a frequency threshold.
#      - Returns:
#          * hdr_display / ftr_display: one representative set of common lines
#            (useful for debugging / logging)
#          * common_hdr_norms / common_ftr_norms: sets of normalized strings
#            that should be removed.
#
#   3) build_clean_body_pages(pages, common_hdr_norms, common_ftr_norms)
#      - Produces final cleaned page text by:
#          * keeping non-common header lines (page-specific titles) at top
#          * keeping body lines, but stripping common footers
#      - Key nuance: body lines do NOT strip common headers (only common footers)
#        to avoid mistakenly removing real content that happens to match a header word.
#
# Dependencies from common.py:
#   - TOP_RATIO / BOTTOM_RATIO: define the header/footer zones as fractions of page height
#   - COMMON_FRACTION: how many pages a line must appear on to be “common”
#   - _normalize_line(): canonicalize lines (case/whitespace/punctuation) for comparison
# =============================================================================

from collections import Counter
from typing import List, Dict

from pdfminer.high_level import extract_pages
from pdfminer.layout import LTTextContainer

from common import TOP_RATIO, BOTTOM_RATIO, COMMON_FRACTION, _normalize_line


# =============================================================================
# SECTION 1: PAGE EXTRACTION + ZONE SPLITTING (HEADER / BODY / FOOTER)
# =============================================================================
# We use pdfminer’s layout objects to look at each text container’s coordinates
# and assign it to a zone based on its vertical position on the page.
# =============================================================================

def extract_pages_with_zones(pdf_path: str, top_ratio=TOP_RATIO, bottom_ratio=BOTTOM_RATIO) -> List[Dict]:
    # Use pdfminer to split each page into header/footer/body zones.
    # Returns: [{"headers": [...], "footers": [...], "body_lines": [...]}, ...]
    pages = []
    for page_layout in extract_pages(pdf_path):
        # pdfminer page bbox is (x0, y0, x1, y1) -> y1 is height
        page_height = page_layout.bbox[3]

        # Define “header line boundary” and “footer line boundary” in page coords:
        #   - header_y: anything with its top above this is considered header content
        #   - footer_y: anything with its bottom below this is considered footer content
        header_y = page_height * (1 - top_ratio)
        footer_y = page_height * bottom_ratio

        headers, footers, body = [], [], []

        # Iterate page elements and grab only text containers
        for element in page_layout:
            if not isinstance(element, LTTextContainer):
                continue

            # element bbox is (x0, y0, x1, y1)
            y0, y1 = element.bbox[1], element.bbox[3]
            text = element.get_text()
            if not text:
                continue

            # Split container text into non-empty lines
            lines = [ln for ln in text.splitlines() if ln.strip()]
            if not lines:
                continue

            # Assign the container’s lines to one of the zones
            if y1 > header_y:
                # Container is in the top region of the page
                headers.extend(lines)
            elif y0 < footer_y:
                # Container is in the bottom region of the page
                footers.extend(lines)
            else:
                # Container is in the middle region of the page
                body.extend(lines)

        # Store this page’s zoned lines
        pages.append({"headers": headers, "footers": footers, "body_lines": body})

    return pages


# =============================================================================
# SECTION 2: DETECT COMMON HEADER/FOOTER LINES (REPEATED “CHROME”)
# =============================================================================
# We identify which lines appear on many pages and should be removed.
# This is done separately for headers and footers.
#
# Key detail:
#   - We normalize lines before counting (_normalize_line) so small differences
#     (extra whitespace, casing) don’t prevent matching.
#   - We count presence-per-page (set) to avoid a single page inflating counts.
# =============================================================================

def detect_common_lines(pages, fraction=COMMON_FRACTION):
    # A header/footer line is considered "common" if it appears on at least:
    #   fraction * n_pages
    # and at least 2 pages total (so we don’t treat one-off text as common).
    header_counter = Counter()
    footer_counter = Counter()

    for p in pages:
        # Track unique normalized lines seen on THIS page
        hdr_seen = set()
        ftr_seen = set()

        # Normalize each header line and add it once per page
        for ln in p["headers"]:
            norm = _normalize_line(ln)
            if norm:
                hdr_seen.add(norm)

        # Normalize each footer line and add it once per page
        for ln in p["footers"]:
            norm = _normalize_line(ln)
            if norm:
                ftr_seen.add(norm)

        # Update global counters using per-page sets
        for norm in hdr_seen:
            header_counter[norm] += 1
        for norm in ftr_seen:
            footer_counter[norm] += 1

    # Determine threshold for “common”:
    # - at least 2 pages
    # - and at least fraction * n_pages
    n_pages = max(1, len(pages))
    threshold = max(2, int(round(n_pages * fraction)))

    # Sets of normalized lines that are considered common chrome
    common_hdr_norms = {n for n, c in header_counter.items() if c >= threshold}
    common_ftr_norms = {n for n, c in footer_counter.items() if c >= threshold}

    # hdr_display/ftr_display are representative original lines (not normalized)
    # These are useful for debugging/logging: “what are we removing?”
    hdr_display, ftr_display = [], []
    seen_h, seen_f = set(), set()

    # Walk pages in order and pick the first original instance for each common norm
    for p in pages:
        for ln in p["headers"]:
            norm = _normalize_line(ln)
            if norm in common_hdr_norms and norm not in seen_h:
                hdr_display.append(ln.strip())
                seen_h.add(norm)

        for ln in p["footers"]:
            norm = _normalize_line(ln)
            if norm in common_ftr_norms and norm not in seen_f:
                ftr_display.append(ln.strip())
                seen_f.add(norm)

        # If we’ve collected all common norms, stop early
        if seen_h == common_hdr_norms and seen_f == common_ftr_norms:
            break

    return hdr_display, ftr_display, common_hdr_norms, common_ftr_norms


# =============================================================================
# SECTION 3: BUILD CLEANED PAGE TEXT (REMOVE COMMON CHROME, KEEP REAL CONTENT)
# =============================================================================
# This produces the final “clean pages” list (strings). The logic is careful:
#
#   - From HEADER zone:
#       * remove common headers AND common footers (both are chrome)
#       * keep page-specific header lines (e.g. section titles)
#       * dedupe header lines within a page (multiple text boxes can repeat)
#
#   - From BODY zone:
#       * remove only common footers (page numbers etc. often leak into body)
#       * DO NOT remove common headers here
#         (because body text might contain words that happen to match a header)
# =============================================================================

def build_clean_body_pages(pages, common_hdr_norms, common_ftr_norms):
    # See docstring in original: important nuance is body strips only footers.
    cleaned_pages = []
    for p in pages:
        out_lines = []
        seen_page_hdr_norms = set()

        # ---------------------------------------------------------------------
        # 1) Prepend NON-common headers (page-specific titles) to the output
        # ---------------------------------------------------------------------
        for ln in p["headers"]:
            norm = _normalize_line(ln)

            # Strip chrome: anything common across pages (header OR footer)
            if norm in common_hdr_norms or norm in common_ftr_norms:
                continue

            # Avoid duplicate header lines from multiple overlapping text containers
            if norm in seen_page_hdr_norms:
                continue

            seen_page_hdr_norms.add(norm)
            out_lines.append(ln)

        # ---------------------------------------------------------------------
        # 2) Append body lines, stripping ONLY common footers
        # ---------------------------------------------------------------------
        for ln in p["body_lines"]:
            norm = _normalize_line(ln)

            # Only remove footer chrome from body; keep header-like words in content
            if norm in common_ftr_norms:
                continue

            out_lines.append(ln)

        cleaned_pages.append("\n".join(out_lines).strip())

    return cleaned_pages
