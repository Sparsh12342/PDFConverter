# core.py
# =============================================================================
# HIGH-LEVEL WALKTHROUGH (HOW THE PIECES FIT TOGETHER)
# =============================================================================
# This module is the “pipeline orchestrator” for processing ONE PDF end-to-end.
# It doesn’t do deep parsing itself — it coordinates the specialized modules:
#
#   1) layout_clean.py (pdfminer-based layout cleanup)
#      - extract_pages_with_zones(): split each page into header/footer/body zones
#      - detect_common_lines(): detect repeated header/footer “chrome” to remove
#      - build_clean_body_pages(): produce cleaned per-page text (keep real content)
#
#   2) tables_and_sections.py (table + structured section extraction)
#      - extract_tables_with_pdfplumber(): extract raw tables via pdfplumber
#      - tables_to_pipe_markdown(): parse known sections + fallback tables -> markdown
#      - remove_table_duplicates_from_page(): prevent table content duplication in body text
#
#   3) measures_graphics.py (PyMuPDF-based special layout extraction)
#      - extract_graphic_measures_with_pymupdf(): donut-style A–E measures pages
#      - extract_monthly_attainment_with_pymupdf(): monthly attainment table pages
#
#   4) pie_charts.py (OCR-based extraction)
#      - extract_pie_charts_with_paddleocr(): extract pie-chart style component tables
#
# The orchestrator runs those in a deliberate order and writes a single output
# text file that is organized “by page”:
#   - Page N: cleaned text
#   - [Tables]: markdown tables (if found)
#   - [Pie Charts]: OCR-derived tables (if found)
#
# =============================================================================
# OUTPUT STRUCTURE
# =============================================================================
# For each page, the output file contains:
#   Page X:
#   <cleaned body text with common headers/footers removed>
#
#   [Tables]
#   <pipe markdown tables extracted for that page>
#
#   [Pie Charts]
#   <OCR-derived pie chart table markdown for that page>
#
#   --------------------------------------------------------------------------------
# =============================================================================

from typing import List
from typing import Dict

from layout_clean import (
    extract_pages_with_zones,
    detect_common_lines,
    build_clean_body_pages,
)
from tables_and_sections import (
    extract_tables_with_pdfplumber,
    tables_to_pipe_markdown,
    remove_table_duplicates_from_page,
)
from measures_graphics import (
    extract_graphic_measures_with_pymupdf,
    extract_monthly_attainment_with_pymupdf,
)
from pie_charts import extract_pie_charts_with_paddleocr


# =============================================================================
# SECTION 1: MAIN ENTRYPOINT (PROCESS ONE PDF)
# =============================================================================
# process_single_pdf() coordinates the entire extraction workflow and writes
# the final combined output file.
# =============================================================================

def process_single_pdf(pdf_path: str, output_path: str) -> None:
    """
    Orchestrate the full pipeline for a single PDF:

      1) Use pdfminer-style layout zoning (via layout_clean.py) to build clean text pages.
      2) Use pdfplumber to extract structured tables.
      3) Use PyMuPDF to extract graphic measures (A–E).
      4) Use PyMuPDF to extract monthly attainment tables.
      5) Use PaddleOCR (pie_charts.py) to extract pie-style components.
      6) Build pipe-delimited markdown for tables.
      7) Write everything out to an output text file by page.
    """
    # -------------------------------------------------------------------------
    # Basic logging so users can see progress in the console
    # -------------------------------------------------------------------------
    print()
    print(f"Processing PDF: {pdf_path}")
    print("----------------------------------------")

    # -------------------------------------------------------------------------
    # STEP 1: Extract page text split into header/footer/body zones
    # -------------------------------------------------------------------------
    # NOTE: The print statement says "PyMuPDF", but these functions are implemented
    # in layout_clean.py using pdfminer.extract_pages().
    print("Extracting text layout zones with PyMuPDF...")
    pages = extract_pages_with_zones(pdf_path)

    # -------------------------------------------------------------------------
    # STEP 2: Detect common (repeated) header/footer lines across pages
    # -------------------------------------------------------------------------
    # This finds “chrome” that repeats on many pages (nav, page numbers, etc.).
    print("Detecting common header/footer lines...")
    # detect_common_lines returns:
    #   hdr_display, ftr_display, common_hdr_norms, common_ftr_norms
    hdr_display, ftr_display, common_hdr_norms, common_ftr_norms = detect_common_lines(pages)

    # Optional debugging hook:
    # You can print hdr_display / ftr_display to see what is classified as “common”.
    # print(hdr_display)
    # print(ftr_display)

    # -------------------------------------------------------------------------
    # STEP 3: Build cleaned per-page text (remove common chrome)
    # -------------------------------------------------------------------------
    # Produces final_pages = list[str], where index 0 corresponds to page 1.
    print("Building cleaned per-page body text...")
    final_pages = build_clean_body_pages(pages, common_hdr_norms, common_ftr_norms)

    # -------------------------------------------------------------------------
    # STEP 4: Extract “real tables” via pdfplumber
    # -------------------------------------------------------------------------
    # Produces tables_by_page = {page_number: [table1, table2, ...]}
    print("Extracting tables with pdfplumber...")
    tables_by_page: Dict[int, list] = extract_tables_with_pdfplumber(pdf_path)

    # -------------------------------------------------------------------------
    # STEP 5: Extract donut-style graphic A–E measures via PyMuPDF
    # -------------------------------------------------------------------------
    print("Extracting graphic A–E measures with PyMuPDF...")
    graphic_measures_by_page = extract_graphic_measures_with_pymupdf(pdf_path)

    # -------------------------------------------------------------------------
    # STEP 6: Extract monthly attainment tables via PyMuPDF
    # -------------------------------------------------------------------------
    print("Extracting monthly attainment tables with PyMuPDF...")
    monthly_attainment_by_page = extract_monthly_attainment_with_pymupdf(pdf_path)

    # -------------------------------------------------------------------------
    # STEP 7: Extract pie-chart component tables via OCR (PaddleOCR)
    # -------------------------------------------------------------------------
    print("Extracting pie-chart style component tables with PaddleOCR...")
    pie_charts_by_page = extract_pie_charts_with_paddleocr(pdf_path)

    # -------------------------------------------------------------------------
    # STEP 8: Build pipe-delimited markdown tables/sections per page
    # -------------------------------------------------------------------------
    # tables_to_pipe_markdown() uses:
    #   - final_pages text
    #   - pdfplumber tables
    #   - PyMuPDF graphic measures
    #   - PyMuPDF monthly attainment
    # to produce a best-effort markdown representation for each page.
    print("Building pipe-delimited markdown...")
    page_tables_md = tables_to_pipe_markdown(
        final_pages,
        tables_by_page,
        graphic_measures_by_page,
        monthly_attainment_by_page,
    )

    # -------------------------------------------------------------------------
    # STEP 9: Write everything out as a page-by-page text file
    # -------------------------------------------------------------------------
    print(f"Writing output text file to {output_path}...")
    with open(output_path, "w", encoding="utf-8") as f:
        # Iterate pages using 1-based page numbering for output consistency
        for i, base_page_text in enumerate(final_pages, start=1):
            page_text = base_page_text or ""
            page_table_md = page_tables_md.get(i)

            # -------------------------------------------------------------
            # 9a) Remove table duplicates from the page body text
            # -------------------------------------------------------------
            # This ensures if we extracted a table, we don’t repeat those lines
            # again in the plain text section.
            cleaned_text = remove_table_duplicates_from_page(page_text, page_table_md)
            cleaned_text = (cleaned_text or "").strip()
            base_stripped = (page_text or "").strip()

            # Choose best text to write:
            #   - Prefer cleaned_text if it has content
            #   - Else fallback to raw page text if that has content
            #   - Else mark as blank
            if cleaned_text:
                text_to_write = cleaned_text
            elif base_stripped:
                text_to_write = base_stripped
            else:
                text_to_write = "[blank]"

            # -------------------------------------------------------------
            # 9b) Write the page’s cleaned text
            # -------------------------------------------------------------
            f.write(f"Page {i}:\n")
            f.write(text_to_write + "\n\n")

            # -------------------------------------------------------------
            # 9c) Write extracted table markdown (if any)
            # -------------------------------------------------------------
            if page_table_md:
                f.write("[Tables]\n")
                f.write(page_table_md + "\n\n")

            # -------------------------------------------------------------
            # 9d) Write OCR-derived pie chart markdown (if any)
            # -------------------------------------------------------------
            pie_md = pie_charts_by_page.get(i)
            if pie_md:
                f.write("[Pie Charts]\n")
                f.write(pie_md + "\n\n")

            # Page separator for readability
            f.write("-" * 80 + "\n\n")

    # Final status message
    print(f"Done. Output written to: {output_path}")
    print()
