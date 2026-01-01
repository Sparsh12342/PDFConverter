# batchExtrack.py
# =============================================================================
# HIGH-LEVEL WALKTHROUGH (HOW THE PIECES FIT TOGETHER)
# =============================================================================
# This script is a simple “batch runner” for the PDF extraction pipeline.
# Instead of processing a single PDF, it:
#
#   1) Prompts the user for a folder path containing PDF files
#   2) Validates that the folder exists and contains PDFs
#   3) Creates an "outputs" folder inside the input folder
#   4) Iterates through every PDF (sorted by filename)
#   5) Calls core.process_single_pdf() for each PDF
#   6) Writes one output text file per input PDF into the outputs folder
#
# Dependencies:
#   - common.OUTPUT_EXTENSION: determines output file extension (e.g. ".txt")
#   - core.process_single_pdf(): the full extraction pipeline for one PDF
#
# Output naming:
#   - For input "Plan.pdf"
#   - Output becomes "PlanEXTRACTED" + OUTPUT_EXTENSION, e.g. "PlanEXTRACTED.txt"
# =============================================================================
#
# How to run (as the header comments say):
#   - Run this script in an environment where all dependencies are installed.
#   - It prompts you for the path to a folder of PDFs.
#   - Outputs are written to: <input_folder>/outputs/
#
# NOTE:
#   The header comment mentions "TuesdayOutputs" on Desktop, but the code
#   actually writes to an "outputs" folder inside the input folder.
# =============================================================================

import os

from common import OUTPUT_EXTENSION
from core import process_single_pdf


# =============================================================================
# SECTION 1: MAIN PROGRAM
# =============================================================================
# This is the command-line entrypoint that:
#   - reads user input
#   - discovers PDFs
#   - creates output folder
#   - processes each PDF sequentially
# =============================================================================

def main():
    # -------------------------------------------------------------------------
    # 1) Prompt user for the folder path containing PDFs
    # -------------------------------------------------------------------------
    folder = input("Enter the path to the folder containing the PDFs: ").strip()

    # Guard: empty input
    if not folder:
        print("No folder path provided.")
        return

    # Guard: ensure folder exists
    if not os.path.isdir(folder):
        print(f"Not a valid folder: {folder}")
        return

    # -------------------------------------------------------------------------
    # 2) Collect PDF filenames (sorted for deterministic processing order)
    # -------------------------------------------------------------------------
    pdf_files = sorted(
        f for f in os.listdir(folder)
        if f.lower().endswith(".pdf")
    )

    # Guard: no PDFs found
    if not pdf_files:
        print(f"No PDF files found in folder: {folder}")
        return

    # Print discovered PDFs for user visibility
    print(f"Found {len(pdf_files)} PDF(s):")
    for i, name in enumerate(pdf_files, start=1):
        print(f"  {i}. {name}")

    # -------------------------------------------------------------------------
    # 3) Create output directory
    # -------------------------------------------------------------------------
    # ✅ Code uses: <input_folder>/outputs
    # (This differs from the top comment that mentions "TuesdayOutputs" on Desktop.)
    output_root = os.path.join(folder, "outputs")
    os.makedirs(output_root, exist_ok=True)
    print(f"\nAll outputs will be written to: {output_root}\n")

    # -------------------------------------------------------------------------
    # 4) Process each PDF using the core pipeline
    # -------------------------------------------------------------------------
    for idx, filename in enumerate(pdf_files, start=1):
        pdf_path = os.path.join(folder, filename)

        # Split filename into stem + extension
        stem, _ = os.path.splitext(filename)

        # Output filename convention: "<stem>EXTRACTED<OUTPUT_EXTENSION>"
        output_stem = f"{stem}EXTRACTED"
        output_name = output_stem + OUTPUT_EXTENSION

        output_path = os.path.join(output_root, output_name)

        # Console logging for progress tracking
        print("=" * 80)
        print(f"[{idx}] Input: {pdf_path}  ->  Output: {output_path}")

        # Core processing: performs the full extraction for this single PDF
        process_single_pdf(pdf_path, output_path)


# =============================================================================
# SECTION 2: SCRIPT ENTRYPOINT
# =============================================================================
# This ensures main() runs only when executing this file directly:
#   python batchExtrack.py
# and not when importing it as a module.
# =============================================================================

if __name__ == "__main__":
    main()
