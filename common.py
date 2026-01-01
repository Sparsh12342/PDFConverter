# common.py
# WHAT THIS CODE DOES:
# This module contains common configuration constants and helper functions
# used across multiple modules in the PDF extraction pipeline.
import re

# -------------------------------------------------------------------
# Configuration / constants (shared)
# -------------------------------------------------------------------
TOP_RATIO = 0.08
BOTTOM_RATIO = 0.08

# A header/footer is "common" if it appears on at least this fraction
# of pages (and on >= 2 pages total).
COMMON_FRACTION = 0.5

BASE_OUTPUT_PREFIX = "Aortic"  # kept for historical reasons
OUTPUT_EXTENSION = ""          # set to ".txt" if you want extensions

# vertical cutoff for "graphic summary" zone (top part of page)
GRAPHIC_TOP_ZONE_RATIO = 0.65


# -------------------------------------------------------------------
# Shared helpers
# -------------------------------------------------------------------

def _normalize_line(s: str) -> str:
    s = s.strip()
    s = s.strip("-–—_=+*•·●|,;:()[]{}")
    s = re.sub(r"\s+", " ", s.lower())
    return s


def md_escape(text: str) -> str:
    """Escape characters that break markdown tables."""
    if text is None:
        return ""
    text = str(text).replace("\n", " ")
    text = re.sub(r"\s+", " ", text)
    # Escape pipe so it doesn't create extra columns
    return text.replace("|", r"\|").strip()
