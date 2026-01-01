# tables_and_sections.py
# =============================================================================
# HIGH-LEVEL WALKTHROUGH (HOW THE PIECES FIT TOGETHER)
# =============================================================================
# This file’s job is: take PDF page content (as text and/or detected tables) and
# produce clean Markdown tables for “structured” plan sections.
#
# Think of it as a pipeline of increasingly-generic extraction:
#
#   A) Text/Table Extraction (pdfplumber)
#      - extract_tables_with_pdfplumber(): pulls raw tables when possible
#      - extract_attainment_table_from_plumber_page(): fallback when no table is detected
#
#   B) Section Parsers (interpret page text into structured rows)
#      - parse_attainment_sections(): Attainment vs Earnings tables (many variants)
#      - parse_over_quota_quarterly_rates(): Q1–Q4 rate row
#      - parse_stagnant_inventory_sections(): Q1 vs Q2–Q4 descriptive block
#      - parse_three_column_revenue_table(): vertical 3-column earnings layout
#      - parse_payout_example_sections(): A–E component “Payout Example” page
#      - parse_additional_incentives_sections(): plan summary “Additional Incentives”
#      - parse_payout_tables_page(): “Payout Tables” page (Service + Consumables)
#      - parse_measure_sections(): imported, handles measure pages (A–E layouts)
#
#   C) Markdown Builders (convert parsed structure → Markdown tables)
#      - build_attainment_markdown()
#      - build_over_quota_rates_markdown()
#      - build_stagnant_inventory_markdown()
#      - build_three_column_revenue_markdown()
#      - build_payout_example_markdown()
#      - build_payout_tables_markdown()
#      - build_measure_markdown(): imported, renders measure pages
#
#   D) Orchestration (per-page decision engine)
#      - tables_to_pipe_markdown(): runs the “best” specialized parser first,
#        then falls back to generic pdfplumber tables last.
#
#   E) Cleanup Utilities
#      - remove_table_duplicates_from_page(): prevents repeating the same content
#        in both body text and generated table markdown.
#
# =============================================================================
# NOTES / GOTCHAS
# =============================================================================
# - PDF text extraction is messy: rows may wrap, columns collapse into one line,
#   bullets may appear as standalone numbers, etc. That’s why there are many
#   heuristics and stop-conditions.
# - md_escape() and _normalize_line() come from `common` and are critical for:
#   - safe Markdown output (escaping pipes, etc.)
#   - duplicate detection (normalizing text before comparisons)
# =============================================================================

import re
from collections import OrderedDict
from typing import Optional, Dict, List

import pdfplumber

from common import md_escape, _normalize_line
from measures_graphics import build_measure_markdown, parse_measure_sections


# =============================================================================
# SECTION 1: LINE-LEVEL HELPERS
# =============================================================================
# These helpers operate on single lines of text and are building blocks for
# higher-level parsers (especially Attainment/Earnings tables).
# =============================================================================

def _split_attainment_and_earnings(s: str):
    """
    Split a line from an Attainment / Earnings table into (attainment, earnings).

    Why this exists:
      PDF text extraction often collapses two columns into one line, so we need
      to infer the split point.

    Handles:
      - '$' based rows:  '75% $1,000'  -> ('75%', '$1,000')
      - % ranges:        '75% to 80% +8% per 1% quota attainment'
      - single %:        '≤75% 0%'
      - narrative earn:  '>100% Commission on revenue over quota*'
      - leading bullets: '1 75% to 80% +8% ...' (drops leading bullet)
    """
    # Normalize whitespace so rules don’t depend on inconsistent spacing
    s = re.sub(r"\s+", " ", s).strip()

    # Drop leading numeric bullets like "1 " so they don’t interfere with parsing
    s = re.sub(r"^\d+\s+", "", s)

    if not s:
        return None

    # If there’s a '$', assume earnings starts at the first dollar sign
    if "$" in s:
        idx = s.index("$")
        att = s[:idx].strip()
        earn = s[idx:].strip()
        if att and earn:
            return att, earn
        return None

    # Otherwise, split based on locating a "% token" boundary
    tokens = s.split()
    percent_idxs = [i for i, t in enumerate(tokens) if "%" in t]
    if not percent_idxs:
        return None

    # Special case: ranges like "75% to 80% ..."
    if (
        len(tokens) >= 3
        and "%" in tokens[0]
        and tokens[1].lower() in {"to", "-", "–"}
    ):
        end_att = None
        for j in range(2, len(tokens)):
            if "%" in tokens[j]:
                end_att = j
                break
        if end_att is None:
            end_att = percent_idxs[0]
    else:
        # Simple case: attainment ends at the first percent-bearing token
        end_att = percent_idxs[0]

    att_tokens = tokens[: end_att + 1]
    earn_tokens = tokens[end_att + 1 :]

    att = " ".join(att_tokens).strip()
    earn = " ".join(earn_tokens).strip()

    if not att or not earn:
        return None

    return att, earn


# =============================================================================
# SECTION 2: ATTAINMENT / EARNINGS PARSING (MOST IMPORTANT SECTION)
# =============================================================================
# parse_attainment_sections() is the “Swiss Army knife” for plan payout tables.
# It tries multiple layout strategies because plan PDFs vary a lot.
# =============================================================================

def parse_attainment_sections(page_text: str):
    """
    Parse pages that have an Attainment / Earnings / Payout table.

    Returns:
      (attainment_values, earnings_values) OR None

    Layouts supported:
      - Hyper Commissions pages (special format)
      - Combined header layouts (Attainment + Quarterly Earnings on one line)
      - Split header layouts (Attainment header elsewhere, earnings header elsewhere)
      - Revenue commissions style (Quarterly header above Attainment)
      - Monthly earnings variants (YTD Quota Attainment / Monthly Earnings)
      - Heuristic fallback: scan lines for "attainment ... $..."
    """
    # Split into lines and keep only non-empty lines for cleaner scanning
    lines = [l.strip() for l in page_text.splitlines()]
    nonempty = [l for l in lines if l]

    # -------------------------------------------------------------------------
    # STRATEGY 1: Hyper Commissions pages
    # -------------------------------------------------------------------------
    # Hyper commissions pages typically contain:
    #   - ranges beginning with ">" and containing "%"
    #   - payout lines containing "commission on ..." and "%"
    if "hyper commissions" in page_text.lower():
        ranges = []
        for i, s in enumerate(nonempty):
            if s.startswith(">") and "%" in s:
                # Some PDFs wrap the range across multiple lines
                parts = [s]
                if (
                    i + 1 < len(nonempty)
                    and "in total aortic sales" in nonempty[i + 1].lower()
                ):
                    parts.append(nonempty[i + 1])

                att = re.sub(r"\s+", " ", " ".join(parts)).strip()
                ranges.append(att)

        payouts = [
            l for l in nonempty
            if "commission on" in l.lower() and "%" in l
        ]

        # Pair ranges with payouts by position
        n = min(len(ranges), len(payouts))
        if n > 0:
            return ranges[:n], payouts[:n]

    # -------------------------------------------------------------------------
    # Helper: Parse rows after a detected header line
    # -------------------------------------------------------------------------
    def parse_after_header(start_idx: int):
        # Accumulate (attainment, earnings) tuples
        rows = []

        # Define when to stop: footer lines, next section headers, etc.
        def is_stop_line(s: str) -> bool:
            s_low = s.lower().strip()
            if not s_low:
                return True
            if s_low.startswith("annual target"):
                return True
            if s_low.startswith("see page"):
                return True
            if "year-end true-up" in s_low:
                return True
            if "over-quota quarterly commission rates" in s_low:
                return True
            if re.fullmatch(r"q1\s+q2\s+q3\s+q4", s_low):
                return True
            return False

        # Walk downward until stop-condition, building rows
        for l in nonempty[start_idx + 1:]:
            if is_stop_line(l):
                break

            # Skip lines that are just numeric bullets like "1 2 3"
            if re.fullmatch(r"\d+(?:\s+\d+)*", l):
                continue

            s = l.strip()
            if not s:
                continue

            # If line looks like a continuation (no %/$/comparators/digits), append to prior row
            if (
                "%" not in s
                and "$" not in s
                and not re.search(r"[<>≥≤]", s)
                and not re.search(r"\d", s)
            ):
                if rows:
                    prev_a, prev_e = rows[-1]
                    rows[-1] = (prev_a + " " + s, prev_e)
                continue

            # Try to split into attainment vs earnings
            split = _split_attainment_and_earnings(s)
            if not split:
                # If split fails, treat as continuation of prior attainment cell
                if rows:
                    prev_a, prev_e = rows[-1]
                    rows[-1] = (prev_a + " " + s, prev_e)
                continue

            att, earn = split
            rows.append((att, earn))

        if rows:
            attainment_vals = [a for a, _ in rows]
            earnings_vals = [e for _, e in rows]
            return attainment_vals, earnings_vals
        return None

    # -------------------------------------------------------------------------
    # STRATEGY 2: Case A — Combined header
    # -------------------------------------------------------------------------
    # Look for a single header line containing "attainment" plus either:
    #   - quarterly earnings/payout
    #   - monthly earnings
    header_idx = None
    for i, l in enumerate(nonempty):
        low = l.lower()
        if (
            "attainment" in low
            and (
                ("quarterly" in low and ("earnings" in low or "payout" in low))
                or "monthly earnings" in low
            )
        ):
            header_idx = i
            break

    if header_idx is not None:
        parsed = parse_after_header(header_idx)
        if parsed:
            return parsed

    # -------------------------------------------------------------------------
    # STRATEGY 3: Case B — Split headers
    # -------------------------------------------------------------------------
    # Find separate occurrences of:
    #   - "Attainment"
    #   - "Quarterly Earnings" or "Quarterly Payout"
    att_idx = None
    for i, l in enumerate(nonempty):
        if "attainment" in l.lower():
            att_idx = i
            break

    qe_idx = None
    for i, l in enumerate(nonempty):
        low = l.lower()
        if low.startswith("quarterly earnings") or low.startswith("quarterly payout"):
            qe_idx = i
            break

    # Helper heuristic: “value lines” usually contain $ or %
    def is_value_line(s: str) -> bool:
        return "$" in s or "%" in s

    # --- Case B1: classic layout (Attainment values between Attainment and Earnings headers)
    if att_idx is not None and qe_idx is not None and att_idx < qe_idx:
        between = [l for l in nonempty[att_idx + 1:qe_idx] if l.strip()]

        if between:
            attainment_vals = between

            earnings_vals = []
            started = False
            for l in nonempty[qe_idx + 1:]:
                if is_value_line(l):
                    earnings_vals.append(l)
                    started = True
                else:
                    if started:
                        break

            n = min(len(attainment_vals), len(earnings_vals))
            if n > 0:
                return attainment_vals[:n], earnings_vals[:n]

        else:
            # “Key Operating Mechanism” style layout:
            # attainment text is often multi-line, followed by money lines.
            block = []
            for l in nonempty[qe_idx + 1:]:
                low = l.lower().strip()
                if not l.strip():
                    break
                if (
                    low.startswith("*stagnant inventory")
                    or low.startswith("annual target")
                    or low.startswith("see page")
                    or re.match(r"^\d+\.", l.strip())
                ):
                    break
                block.append(l)

            if block:
                # Split the block at each $ line: everything before is attainment text
                dollar_idx = [i for i, l in enumerate(block) if "$" in l]
                rows = []
                start = 0
                for di in dollar_idx:
                    att_text = " ".join(block[start:di]).strip()
                    earn = block[di].strip()
                    if att_text:
                        rows.append((att_text, earn))
                    start = di + 1

                if rows:
                    attainment_vals = [a for a, _ in rows]
                    earnings_vals = [e for _, e in rows]
                    return attainment_vals, earnings_vals

    # --- Case B2: quarterly header above attainment (revenue commissions pages)
    if att_idx is not None and qe_idx is not None and qe_idx < att_idx:
        payout_vals = []
        started = False
        for l in nonempty[qe_idx + 1:att_idx]:
            if is_value_line(l):
                payout_vals.append(l)
                started = True
            else:
                if started:
                    break

        attainment_vals = []
        for l in nonempty[att_idx + 1:]:
            low = l.lower()
            if re.fullmatch(r"\d+(?:\s+\d+)*", l):
                break
            if (
                low.startswith("see page")
                or low.startswith("*includes")
                or low.startswith("**qualifier")
            ):
                break
            if not l.strip():
                break
            attainment_vals.append(l)

        n = min(len(attainment_vals), len(payout_vals))
        if n > 0:
            return attainment_vals, payout_vals

    # -------------------------------------------------------------------------
    # STRATEGY 4: Case C — heuristic scan for "$" lines that also look like attainment
    # -------------------------------------------------------------------------
    rows = []
    for l in nonempty:
        s = l.strip()
        low = s.lower()

        if "$" not in s:
            continue
        if "annual target" in low or "year-end true-up" in low or "non-recoverable draw" in low:
            continue
        if not re.search(r"\d", s):
            continue
        if "%" not in s and not re.search(r"[<>≥≤]", s) and "achieved" not in low:
            continue

        idx = s.index("$")
        att = s[:idx].strip()
        earn = s[idx:].strip()
        if not att:
            continue
        rows.append((att, earn))

    if rows:
        attainment_vals = [a for a, _ in rows]
        earnings_vals = [e for _, e in rows]
        return attainment_vals, earnings_vals

    return None


# =============================================================================
# SECTION 3: OVER-QUOTA QUARTERLY COMMISSION RATES
# =============================================================================

def parse_over_quota_quarterly_rates(page_text: str):
    # Parse:
    #   *Over-Quota Quarterly Commission Rates
    #   Q1 Q2 Q3 Q4
    #   2.75% 5.5% 8.25% 11%
    lower = page_text.lower()
    if "over-quota quarterly commission rates" not in lower:
        return None

    lines = [l.strip() for l in page_text.splitlines() if l.strip()]
    if not lines:
        return None

    # Find the block label
    start_idx = None
    for i, l in enumerate(lines):
        if "over-quota quarterly commission rates" in l.lower():
            start_idx = i
            break
    if start_idx is None:
        return None

    # Find the Q1..Q4 header line
    header_idx = None
    for j in range(start_idx + 1, len(lines)):
        if re.search(r"\bQ1\b", lines[j]) and re.search(r"\bQ4\b", lines[j]):
            header_idx = j
            break
    if header_idx is None:
        return None

    header_line = lines[header_idx]
    headers = [tok for tok in header_line.split() if tok.upper().startswith("Q")]
    if not headers:
        return None

    # Find the first line after headers containing % values
    rate_line = None
    for k in range(header_idx + 1, len(lines)):
        if "%" in lines[k]:
            rate_line = lines[k]
            break
    if rate_line is None:
        return None

    tokens = rate_line.split()
    rates = [t for t in tokens if "%" in t]
    if len(rates) >= len(headers):
        rates = rates[:len(headers)]

    if len(rates) != len(headers):
        return None

    return headers, rates


def build_over_quota_rates_markdown(headers, rates) -> str:
    # Convert parsed headers + rates into a markdown table block
    md = []
    md.append("[Over-Quota Quarterly Commission Rates]")
    md.append("| " + " | ".join(md_escape(h) for h in headers) + " |")
    md.append("| " + " | ".join(["---"] * len(headers)) + " |")
    md.append("| " + " | ".join(md_escape(r) for r in rates) + " |")
    return "\n".join(md)


# =============================================================================
# SECTION 4: STAGNANT INVENTORY (Q1 vs Q2–Q4)
# =============================================================================

def parse_stagnant_inventory_sections(page_text: str):
    # Parse the '*Stagnant Inventory' block into two columns:
    # typically "Q1" and "Q2-Q4".
    if "stagnant inventory" not in page_text.lower():
        return None

    lines = [l.strip() for l in page_text.splitlines()]
    nonempty = [l for l in lines if l]

    # Find where the section starts
    start_idx = None
    for i, l in enumerate(nonempty):
        if "stagnant inventory" in l.lower():
            start_idx = i
            break
    if start_idx is None:
        return None

    # The next line usually contains the header labels
    header_idx = None
    for j in range(start_idx + 1, len(nonempty)):
        if nonempty[j]:
            header_idx = j
            break
    if header_idx is None:
        return None

    header_line = nonempty[header_idx]

    # Try to detect "Q1", "Q2-Q4", etc.
    headers = re.findall(r"Q\d(?:-[Q\d]+)?", header_line)
    if len(headers) < 2:
        headers = header_line.split()

    # If still insufficient, attempt a common default pattern
    if len(headers) < 2:
        if headers and headers[0].upper() == "Q1":
            headers = ["Q1", "Q2-Q4"]
        else:
            return None

    headers = headers[:2]

    # Often the content is split via bullet numbering "1." and "2."
    bullet_idxs = []
    for k in range(header_idx + 1, len(nonempty)):
        if nonempty[k].startswith("1."):
            bullet_idxs.append(k)
        if nonempty[k].lower().startswith("annual target") or nonempty[k].startswith("Page "):
            break

    # Join a list of lines into a clean sentence-like block
    def clean_block(block_lines):
        text = " ".join(block_lines)
        text = re.sub(r"\s+", " ", text).strip()
        return text

    # Bullet-based split (best case)
    if len(bullet_idxs) >= 2:
        idx1, idx2 = bullet_idxs[0], bullet_idxs[1]
        q1_lines = nonempty[idx1:idx2]
        q2_lines = nonempty[idx2:]
        q1_text = clean_block(q1_lines)
        q2_text = clean_block(q2_lines)
        return headers, [q1_text, q2_text]

    # Alternative split: search for where Q2 header appears later
    q1_header_idx = header_idx
    q2_header_idx = None
    for k in range(q1_header_idx + 1, len(nonempty)):
        if re.search(r"\bQ2(?:-Q4)?\b", nonempty[k]):
            q2_header_idx = k
            break

    if q2_header_idx is None:
        q1_lines = nonempty[q1_header_idx + 1:]
        q2_lines = []
    else:
        q1_lines = nonempty[q1_header_idx + 1:q2_header_idx]
        q2_lines = nonempty[q2_header_idx + 1:]

    q1_text = clean_block(q1_lines)
    q2_text = clean_block(q2_lines)

    return headers, [q1_text, q2_text]


def build_stagnant_inventory_markdown(headers, col_texts):
    # Render Q1 vs Q2-Q4 content into a markdown table
    h1 = md_escape(headers[0]) if headers else "Q1"
    h2 = md_escape(headers[1]) if len(headers) > 1 else "Q2"

    c1 = md_escape(col_texts[0]) if col_texts else ""
    c2 = md_escape(col_texts[1]) if len(col_texts) > 1 else ""

    lines = []
    lines.append("[Stagnant Inventory]")
    lines.append(f"| {h1} | {h2} |")
    lines.append("| --- | --- |")
    lines.append(f"| {c1} | {c2} |")
    return "\n".join(lines)


# =============================================================================
# SECTION 5: PDFPLUMBER TABLE EXTRACTION (RAW TABLES)
# =============================================================================

def extract_attainment_table_from_plumber_page(page):
    # Fallback when pdfplumber doesn’t detect a table, but the text clearly
    # contains an Attainment/Quarterly Earnings layout.
    text = page.extract_text() or ""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return None

    # Find a header line that indicates an attainment + quarterly earnings table
    header_idx = None
    for i, ln in enumerate(lines):
        low = ln.lower()
        if "attainment" in low and "quarterly" in low and ("earnings" in low or "payout" in low):
            header_idx = i
            break

    if header_idx is None:
        return None

    rows = []

    # Parse subsequent lines into [attainment, earnings]
    for ln in lines[header_idx + 1:]:
        low = ln.lower()

        # Stop at typical footers/next sections
        if low.startswith("annual target") or low.startswith("see page") or "year-end true-up" in low:
            break

        # Skip numeric-only lines (often bullet artifacts)
        if re.fullmatch(r"\d+(?:\s+\d+)*", ln):
            continue

        if not ln:
            continue

        # Split into attainment vs earnings
        if "$" in ln:
            dollar_idx = ln.index("$")
            att = ln[:dollar_idx].strip()
            earn = ln[dollar_idx:].strip()
        else:
            # Last-resort: split on last whitespace
            parts = ln.rsplit(" ", 1)
            if len(parts) != 2:
                continue
            att, earn = parts[0].strip(), parts[1].strip()

        if not att:
            continue

        rows.append([att, earn])

    if not rows:
        return None

    # Return a “table-like” structure consistent with pdfplumber output
    table = [["Attainment", "Quarterly Earnings"]]
    table.extend(rows)
    return table


def extract_tables_with_pdfplumber(pdf_path: str) -> Dict[int, List[List[List[str]]]]:
    # Extract tables from every page. If none are found, try the attainment fallback.
    tables_by_page: Dict[int, List[List[List[str]]]] = {}

    with pdfplumber.open(pdf_path) as pdf:
        for page_idx, page in enumerate(pdf.pages, start=1):
            raw_tables = page.extract_tables()
            norm_tables = []

            # Normalize: strip whitespace, turn None into ""
            for tbl in raw_tables:
                if not tbl:
                    continue
                normalized = []
                for row in tbl:
                    normalized.append([(cell or "").strip() for cell in row])

                # Keep only tables with at least one non-empty cell
                if normalized and any(any(cell.strip() for cell in row) for row in normalized):
                    norm_tables.append(normalized)

            # If pdfplumber finds no tables, attempt the attainment fallback
            if not norm_tables:
                att_table = extract_attainment_table_from_plumber_page(page)
                if att_table:
                    norm_tables.append(att_table)

            if norm_tables:
                tables_by_page[page_idx] = norm_tables

    return tables_by_page


# =============================================================================
# SECTION 6: MARKDOWN BUILDERS (STRUCTURED DATA → MARKDOWN)
# =============================================================================

def clean_header_label(h):
    # Escape header labels to avoid markdown breakage (e.g., pipes)
    return md_escape(h)


def build_attainment_markdown(attainment_vals, earnings_vals, earnings_label="Quarterly Earnings"):
    # Build a standard 2-column attainment table
    lines = []
    lines.append(f"| Attainment | {md_escape(earnings_label)} |")
    lines.append("| --- | --- |")

    for a, e in zip(attainment_vals, earnings_vals):
        lines.append(f"| {md_escape(a)} | {md_escape(e)} |")

    return "\n".join(lines)


def build_additional_incentives_markdown(rows: List[tuple]) -> str:
    # NOTE: This function is duplicated later in the original file; last one wins.
    lines = []
    lines.append("[Additional Incentives]")
    lines.append("| Component | Description |")
    lines.append("| --- | --- |")
    for label, desc in rows:
        lines.append(f"| {md_escape(label)} | {md_escape(desc)} |")
    return "\n".join(lines)


# =============================================================================
# SECTION 7: 3-COLUMN “VERTICAL” QUARTERLY EARNINGS PARSER + BUILDER
# =============================================================================

def parse_three_column_revenue_table(page_text: str):
    # Parse pages where:
    #   - attainment lines (% ranges) appear
    #   - followed by one or more $ lines (DM + SrDM values)
    lines = [l.strip() for l in page_text.splitlines()]
    nonempty = [l for l in lines if l.strip()]
    if not nonempty:
        return None

    if "quarterly earnings" not in page_text.lower():
        return None

    # Start parsing just after the "Quarterly Earnings" line
    start_idx = None
    for i, l in enumerate(nonempty):
        if "quarterly earnings" in l.lower():
            start_idx = i + 1
            break
    if start_idx is None:
        return None

    # Identify attainment lines (percent-based, not money)
    def is_attainment_line(s: str) -> bool:
        s_low = s.lower()
        if "%" in s and "$" not in s:
            return True
        if (" to " in s_low or "–" in s or "-" in s) and "%" in s and "$" not in s:
            return True
        return False

    # Identify money lines (contain $)
    def is_money_line(s: str) -> bool:
        return "$" in s

    rows = []
    i = start_idx

    # Skip role labels that might appear immediately after header
    while i < len(nonempty) and nonempty[i].lower() in ("district manager", "senior district manager"):
        i += 1

    # Main scan: attainment line → gather money lines → create row
    while i < len(nonempty):
        line = nonempty[i].strip()
        low = line.lower()

        if low.startswith("annual target") or "year-end true-up" in low or low.startswith("see page"):
            break

        if not is_attainment_line(line):
            i += 1
            continue

        attainment = re.sub(r"\s+", " ", line.strip())
        i += 1

        money_block = []
        while i < len(nonempty):
            nxt = nonempty[i].strip()
            nxt_low = nxt.lower()

            if not nxt:
                i += 1
                continue

            if is_attainment_line(nxt):
                break

            if nxt_low.startswith("annual target") or "year-end true-up" in nxt_low or nxt_low.startswith("see page"):
                break

            if is_money_line(nxt):
                money_block.append(re.sub(r"\s+", " ", nxt.strip()))
                i += 1
                continue

            break

        if not money_block:
            continue

        # Map money_block into DM and SrDM slots
        dm_val = ""
        sr_val = ""
        n = len(money_block)
        if n == 1:
            dm_val = money_block[0]
            sr_val = ""
        elif n == 2:
            dm_val, sr_val = money_block
        else:
            # If lots of values, split evenly when possible
            if n % 2 == 0:
                half = n // 2
                dm_val = " ".join(money_block[:half])
                sr_val = " ".join(money_block[half:])
            else:
                dm_val = money_block[0]
                sr_val = " ".join(money_block[1:])

        rows.append([attainment, dm_val, sr_val])

    if len(rows) < 2:
        return None

    headers = ["Attainment", "District Manager Earnings", "Senior District Manager Earnings"]
    return headers, rows


def build_three_column_revenue_markdown(headers, rows):
    # Render parsed 3-column rows into markdown
    md = []
    md.append("[Quarterly Earnings]")
    md.append(f"| {md_escape(headers[0])} | {md_escape(headers[1])} | {md_escape(headers[2])} |")
    md.append("| --- | --- | --- |")
    for att, dm, sr in rows:
        md.append(f"| {md_escape(att)} | {md_escape(dm)} | {md_escape(sr)} |")
    return "\n".join(md)


# =============================================================================
# SECTION 8: PAYOUT EXAMPLE PARSER + BUILDER
# =============================================================================

def parse_payout_example_sections(page_text: str):
    # Parse a “Payout Example” page into (Component, How It Works, Example).
    if "payout example" not in page_text.lower():
        return None

    lines = [l.strip() for l in page_text.splitlines() if l.strip()]
    if not lines:
        return None

    # Start after “How it works”
    start_idx = None
    for i, l in enumerate(lines):
        if "how it works" in l.lower():
            start_idx = i + 1
            break
    if start_idx is None:
        return None

    segment = lines[start_idx:]

    # Identify section starts: A.–E. and/or numeric blocks
    starts = []
    for i, l in enumerate(segment):
        if re.match(r"^[A-E]\.", l) or re.match(r"^\d\.", l):
            starts.append(i)

    if not starts:
        return None

    starts.append(len(segment))
    rows = []

    # Each block becomes one row if we can locate an example portion
    for s_idx, e_idx in zip(starts, starts[1:]):
        block = segment[s_idx:e_idx]
        if not block:
            continue

        first = block[0]

        # Skip numeric step “1.” rows (often not a component)
        if re.match(r"^1\.", first):
            continue

        # Find where the example begins ($... or Achieved...)
        example_start = None
        for k in range(1, len(block)):
            b = block[k]
            low = b.lower()
            if b.startswith("$") or low.startswith("achieved"):
                example_start = k
                break

        if example_start is None:
            continue

        component = first
        how_lines = block[1:example_start]
        example_lines = block[example_start:]

        how_text = re.sub(r"\s+", " ", " ".join(how_lines)).strip() if how_lines else ""
        example_text = re.sub(r"\s+", " ", " ".join(example_lines)).strip()

        rows.append((component, how_text, example_text))

    return rows or None


def build_payout_example_markdown(rows):
    # Render payout example rows to markdown
    md = []
    md.append("[Payout Example]")
    md.append("| Component | How It Works | Example |")
    md.append("| --- | --- | --- |")
    for comp, how, ex in rows:
        md.append(f"| {md_escape(comp)} | {md_escape(how)} | {md_escape(ex)} |")
    return "\n".join(md)


# =============================================================================
# SECTION 9: ADDITIONAL INCENTIVES (PLAN SUMMARY) PARSER + BUILDER
# =============================================================================

def parse_additional_incentives_sections(page_text: str):
    # Parse plan summary section into rows of (label, description).
    if "Sales Incentive Plan Summary" not in page_text:
        return None

    lines = [l.strip() for l in page_text.splitlines()]
    nonempty = [l for l in lines if l]

    # Labels we recognize + how to detect them
    label_patterns = OrderedDict([
        ("Recoverable Draw", re.compile(r"^Recoverable Draw\b", re.IGNORECASE)),
        ("Inventory Management", re.compile(r"^Inventory Management\b", re.IGNORECASE)),
        ("Hyper Commissions", re.compile(r"^(?:D\.\s*)?Hyper Commissions\b", re.IGNORECASE)),
        ("Teamed Territories", re.compile(r"^Teamed Territories\b", re.IGNORECASE)),
    ])

    collected = {label: [] for label in label_patterns}
    current_label = None

    # Skip boilerplate / headings / placeholder values
    def is_noise(line: str) -> bool:
        lower = line.lower()
        if lower in {
            "payouts how it works",
            "additional incentives how it works",
            "annual target",
            "varies",
            "varies by territory",
        }:
            return True
        if re.fullmatch(r"\$\d[\d,]*(\.\d+)?", line):
            return True
        return False

    for line in nonempty:
        matched_label = None

        # If the line starts a new label section, switch collection target
        for label, pat in label_patterns.items():
            m = pat.match(line)
            if m:
                matched_label = label
                rest = line[m.end():].strip(" -–:.")
                if rest:
                    collected[label].append(rest)
                current_label = label
                break

        if matched_label:
            continue

        # Otherwise, if inside a section and not noise, collect line into description
        if current_label and not is_noise(line):
            collected[current_label].append(line)

    # Convert collected text into final rows
    rows = []
    for label, parts in collected.items():
        if not parts:
            continue
        desc = re.sub(r"\s+", " ", " ".join(parts)).strip()
        if desc:
            rows.append((label, desc))

    return rows or None


def build_additional_incentives_markdown(rows: List[tuple]) -> str:
    # NOTE: Duplicate name; this overwrites the earlier build_additional_incentives_markdown.
    lines = []
    lines.append("[Additional Incentives]")
    lines.append("| Component | Description |")
    lines.append("| --- | --- |")
    for label, desc in rows:
        lines.append(f"| {md_escape(label)} | {md_escape(desc)} |")
    return "\n".join(lines)


# =============================================================================
# SECTION 10: SERVICE + CONSUMABLES “PAYOUT TABLES” PARSER + BUILDER
# =============================================================================

def parse_payout_tables_page(page_text: str):
    # Parse a page that contains both a “Service Payout Table” and “Consumables Payout Table”.
    lower = page_text.lower()
    if "payout tables" not in lower:
        return None
    if "service payout table" not in lower or "consumables payout table" not in lower:
        return None

    lines = [l.strip() for l in page_text.splitlines() if l.strip()]
    if not lines:
        return None

    svc_idx = cons_idx = None
    for i, l in enumerate(lines):
        low = l.lower()
        if "service payout table" in low and svc_idx is None:
            svc_idx = i
        if "consumables payout table" in low and cons_idx is None:
            cons_idx = i

    if svc_idx is None or cons_idx is None or svc_idx >= cons_idx:
        return None

    svc_block = lines[svc_idx + 1:cons_idx]
    cons_block = lines[cons_idx + 1:]

    def parse_one(block):
        # Remove embedded header line
        filtered = []
        for l in block:
            low = l.lower()
            if "attainment" in low and "earnings" in low and "annual" in low:
                continue
            filtered.append(l)

        # Group lines into rows based on an attainment prefix like "90%"
        rows_raw = []
        current = None
        for l in filtered:
            if re.match(r"^([<>]?\s*\d+%)\b", l):
                if current is not None:
                    rows_raw.append(current)
                current = l
            else:
                if current is not None:
                    current += " " + l
        if current is not None:
            rows_raw.append(current)

        # Split into (attainment, earnings_pct, annual)
        parsed = []
        for r in rows_raw:
            m = re.match(r"^([<>]?\s*\d+%)\s+(.*)$", r)
            if not m:
                continue
            attainment, rest = m.groups()
            rest = rest.strip()

            annual = ""
            earnings_pct = rest
            if "$" in rest:
                dollar_idx = rest.rfind("$")
                earnings_pct = rest[:dollar_idx].strip()
                annual = rest[dollar_idx:].strip()

            parsed.append((attainment, earnings_pct, annual))

        return parsed

    service_rows = parse_one(svc_block)
    consumable_rows = parse_one(cons_block)

    if not service_rows and not consumable_rows:
        return None

    return {
        "service": service_rows,
        "consumables": consumable_rows,
    }


def build_payout_tables_markdown(payout_tables) -> str:
    # Render service + consumables tables into markdown
    md = []

    service_rows = payout_tables.get("service") or []
    if service_rows:
        md.append("[Service Payout Table]")
        md.append("| Attainment | % of Target Earnings | Annual Earnings |")
        md.append("| --- | --- | --- |")
        for att, pct, annual in service_rows:
            md.append(f"| {md_escape(att)} | {md_escape(pct)} | {md_escape(annual)} |")
        md.append("")

    cons_rows = payout_tables.get("consumables") or []
    if cons_rows:
        md.append("[Consumables Payout Table]")
        md.append("| Attainment | % of Target Earnings | Annual Earnings |")
        md.append("| --- | --- | --- |")
        for att, pct, annual in cons_rows:
            md.append(f"| {md_escape(att)} | {md_escape(pct)} | {md_escape(annual)} |")

    return "\n".join(md).strip()


# =============================================================================
# SECTION 11: DEDUPE RAW BODY TEXT VS TABLE MARKDOWN
# =============================================================================

def remove_table_duplicates_from_page(page_text: str, page_table_md: Optional[str]) -> str:
    # If we didn’t generate a table, nothing to dedupe
    if not page_table_md:
        return page_text

    table_norms = []

    # Extract normalized cell contents from the markdown table
    for line in page_table_md.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            continue
        if not line.startswith("|"):
            continue

        cells = [c.strip() for c in line.strip("|").split("|")]

        # Skip markdown separator rows
        if all(re.fullmatch(r"-+", c) for c in cells if c):
            continue

        for cell in cells:
            norm_cell = _normalize_line(cell)
            if norm_cell:
                table_norms.append(norm_cell)

    # Remove page lines that match/contain table cell text
    cleaned_lines = []
    for ln in page_text.splitlines():
        norm_ln = _normalize_line(ln)
        if not norm_ln:
            cleaned_lines.append(ln)
            continue

        if any(
            norm_ln == cell
            or norm_ln in cell
            or cell in norm_ln
            for cell in table_norms
        ):
            continue

        cleaned_lines.append(ln)

    return "\n".join(cleaned_lines).strip()


# =============================================================================
# SECTION 12: PER-PAGE ORCHESTRATION (MAIN ENTRYPOINT)
# =============================================================================
# This is the “router” that decides what parser/builder to use per page.
# Priority order:
#   0) Monthly attainment overrides (from upstream extraction)
#   1) Graphic measures (from upstream extraction)
#   2) Payout Tables page
#   3) Payout Example page
#   4) 3-column vertical earnings
#   5) Text-based measures page
#   6) Attainment + over-quota + stagnant inventory + additional incentives
#   7) Generic pdfplumber tables fallback
# =============================================================================

def tables_to_pipe_markdown(
    final_pages,
    tables_by_page,
    graphic_measures_by_page,
    monthly_attainment_by_page,
) -> Dict[int, str]:
    md_by_page: Dict[int, str] = {}

    # Compute maximum page number across all available sources
    max_page = max(
        len(final_pages),
        max(tables_by_page.keys(), default=0),
        max(graphic_measures_by_page.keys(), default=0),
        max(monthly_attainment_by_page.keys(), default=0),
    )

    for page in range(1, max_page + 1):
        page_text = final_pages[page - 1]

        # 0) Monthly attainment override (highest confidence)
        if page in monthly_attainment_by_page:
            data = monthly_attainment_by_page[page]
            att_vals = data["attainment"]
            earn_vals = data["earnings"]
            over_h = data.get("over_headers") or []
            over_r = data.get("over_rates") or []

            parts = []
            parts.append(
                "[Attainment / Monthly Earnings Table]\n"
                + build_attainment_markdown(
                    att_vals,
                    earn_vals,
                    earnings_label="Monthly Earnings (Percent of YTD Target)",
                )
            )

            if over_h and over_r:
                parts.append(build_over_quota_rates_markdown(over_h, over_r))

            md_by_page[page] = "\n\n".join(parts)
            continue

        # 1) Graphic measures override (from PyMuPDF)
        if page in graphic_measures_by_page:
            measures = graphic_measures_by_page[page]
            md_by_page[page] = build_measure_markdown(
                measures, earnings=None, payout=None
            )
            continue

        # 2) Special payout tables page (service/consumables)
        payout_tables = parse_payout_tables_page(page_text)
        if payout_tables:
            md_by_page[page] = build_payout_tables_markdown(payout_tables)
            continue

        # 3) Payout Example page
        payout_rows = parse_payout_example_sections(page_text)
        if payout_rows:
            md_by_page[page] = build_payout_example_markdown(payout_rows)
            continue

        # 4) 3-column vertical quarterly earnings
        parsed_three = parse_three_column_revenue_table(page_text)
        if parsed_three:
            headers, rows = parsed_three
            md_by_page[page] = build_three_column_revenue_markdown(headers, rows)
            continue

        # 5) Measure page parsing (text-based A–E)
        parsed_measure = parse_measure_sections(page_text)
        if parsed_measure:
            measures_list, earnings, payout = parsed_measure
            md_by_page[page] = build_measure_markdown(
                measures_list, earnings, payout
            )
            continue

        # 6) Attainment + related sub-sections
        parsed_att = parse_attainment_sections(page_text)
        md_parts = []

        if parsed_att:
            attainment_vals, earnings_vals = parsed_att

            lower_page = page_text.lower()
            if "monthly earnings" in lower_page:
                label = "Monthly Earnings (Percent of YTD Target)"
                title = "[Attainment / Monthly Earnings Table]"
            else:
                label = "Quarterly Earnings"
                title = "[Attainment / Quarterly Earnings Table]"

            md_parts.append(
                f"{title}\n"
                + build_attainment_markdown(
                    attainment_vals, earnings_vals, earnings_label=label
                )
            )

            over_quota = parse_over_quota_quarterly_rates(page_text)
            if over_quota:
                h, rates = over_quota
                md_parts.append(build_over_quota_rates_markdown(h, rates))

        parsed_stagnant = parse_stagnant_inventory_sections(page_text)
        if parsed_stagnant:
            headers, col_texts = parsed_stagnant
            md_parts.append(build_stagnant_inventory_markdown(headers, col_texts))

        parsed_additional = parse_additional_incentives_sections(page_text)
        if parsed_additional:
            md_parts.append(build_additional_incentives_markdown(parsed_additional))

        if md_parts:
            md_by_page[page] = "\n\n".join(md_parts)
            continue

        # 7) Generic pdfplumber tables fallback
        tables = tables_by_page.get(page)
        if not tables:
            continue

        blocks = []
        for t_idx, table in enumerate(tables, start=1):
            if not table:
                continue

            raw_header = table[0] or []
            n_cols = len(raw_header)

            # Skip weird 1-col Q-only header tables
            if n_cols == 1 and (raw_header[0] or "").strip() in ("Q1", "Q2-Q4", "Q2–Q4"):
                continue

            # Keep columns that have a header OR any data
            keep_idxs = []
            for i in range(n_cols):
                h = (raw_header[i] or "").strip()
                col_has_data = any(
                    ((row[i] if i < len(row) else "") or "").strip()
                    for row in table[1:]
                )
                if h or col_has_data:
                    keep_idxs.append(i)

            if not keep_idxs:
                continue

            # Build headers (use fallback “Column N” when missing)
            header = []
            for new_idx, old_idx in enumerate(keep_idxs):
                h = (raw_header[old_idx] or "").strip()
                if h:
                    header.append(clean_header_label(h))
                else:
                    header.append(f"Column {new_idx + 1}")

            # Emit markdown for this table
            blocks.append(f"[Table {t_idx}]")
            blocks.append("| " + " | ".join(header) + " |")
            blocks.append("| " + " | ".join(["---"] * len(header)) + " |")

            for row in table[1:]:
                cells = []
                for old_idx in keep_idxs:
                    val = row[old_idx] if old_idx < len(row) else ""
                    cells.append(md_escape(val))
                blocks.append("| " + " | ".join(cells) + " |")
            blocks.append("")

        if blocks:
            md_by_page[page] = "\n".join(blocks).strip()

    return md_by_page
