#!/usr/bin/env python3
"""
Verify company_sources.csv entries against live ATS APIs and portal URLs.
Outputs:
  - company_sources_verified_out.csv  (updated CSV with verification columns)
  - verify_company_sources.log        (detailed debug/error log)
"""

import csv
import logging
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Dict, Optional, Tuple
from urllib.parse import urlparse

import requests

INPUT_CSV = Path("company_sources.csv")
OUTPUT_CSV = Path("company_sources_verified_out.csv")
LOG_FILE = Path("verify_company_sources.log")

MAX_WORKERS = 8
REQUEST_TIMEOUT = 15
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json,text/html,application/xhtml+xml,*/*;q=0.8",
}

# Patterns used to detect an underlying ATS inside a company portal's HTML or redirect URL
ATS_PATTERNS = {
    "greenhouse": re.compile(
        r"https?://(?:boards|job-boards)\.greenhouse\.io/([a-zA-Z0-9_-]+)", re.I
    ),
    "ashby": re.compile(
        r"https?://jobs\.ashbyhq\.com/([a-zA-Z0-9_.-]+)", re.I
    ),
    "lever": re.compile(
        r"https?://jobs\.lever\.co/([a-zA-Z0-9_-]+)", re.I
    ),
    "workday": re.compile(
        r"https?://([a-zA-Z0-9-]+)\.wd\d+\.myworkdayjobs\.com/[^\s\"'<>]*", re.I
    ),
    "icims": re.compile(
        r"https?://([a-zA-Z0-9-]+)\.icims\.com/[^\s\"'<>]*", re.I
    ),
    "smartrecruiters": re.compile(
        r"https?://jobs\.smartrecruiters\.com/([a-zA-Z0-9_-]+)", re.I
    ),
}


def setup_logging() -> logging.Logger:
    logger = logging.getLogger("verify_ats")
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )

    # Detailed log to file
    fh = logging.FileHandler(LOG_FILE, mode="w", encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)

    # Concise progress & errors to console
    ch = logging.StreamHandler(sys.stdout)
    ch.setLevel(logging.INFO)
    ch.setFormatter(fmt)

    logger.addHandler(fh)
    logger.addHandler(ch)
    return logger


def detect_ats_in_text(text: str) -> Optional[Tuple[str, str]]:
    """Return (ats_type, matched_url_or_slug) if an ATS link is found."""
    for ats, pattern in ATS_PATTERNS.items():
        match = pattern.search(text)
        if match:
            if ats in ("greenhouse", "ashby", "lever", "smartrecruiters"):
                return ats, match.group(1)
            return ats, match.group(0)
    return None


def probe_greenhouse(slug: str, logger: logging.Logger, company: str) -> dict:
    url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        if resp.status_code == 200:
            data = resp.json()
            job_count = len(data.get("jobs", []))
            logger.info(f"[OK]    {company} (greenhouse:{slug}) -> {job_count} jobs")
            return {
                "verification_status": "verified",
                "http_status": resp.status_code,
                "detected_ats": "greenhouse",
                "detected_slug_or_url": slug,
                "job_count": job_count,
                "final_url": url,
                "failure_reason": "",
            }
        reason = f"HTTP {resp.status_code} from Greenhouse API (slug may be wrong or migrated)"
        logger.warning(f"[FAIL]  {company} (greenhouse:{slug}) -> {reason}")
        return {
            "verification_status": "failed",
            "http_status": resp.status_code,
            "detected_ats": "",
            "detected_slug_or_url": "",
            "job_count": "",
            "final_url": resp.url,
            "failure_reason": reason,
        }
    except requests.exceptions.RequestException as e:
        reason = f"RequestException: {type(e).__name__}: {e}"
        logger.error(f"[ERROR] {company} (greenhouse:{slug}) -> {reason}")
        return {
            "verification_status": "error",
            "http_status": "",
            "detected_ats": "",
            "detected_slug_or_url": "",
            "job_count": "",
            "final_url": url,
            "failure_reason": reason,
        }
    except ValueError as e:
        reason = f"Invalid JSON response: {e}"
        logger.error(f"[ERROR] {company} (greenhouse:{slug}) -> {reason}")
        return {
            "verification_status": "error",
            "http_status": 200,
            "detected_ats": "",
            "detected_slug_or_url": "",
            "job_count": "",
            "final_url": url,
            "failure_reason": reason,
        }


def probe_ashby(slug: str, logger: logging.Logger, company: str) -> dict:
    url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        if resp.status_code == 200:
            data = resp.json()
            job_count = len(data.get("jobs", []))
            logger.info(f"[OK]    {company} (ashby:{slug}) -> {job_count} jobs")
            return {
                "verification_status": "verified",
                "http_status": resp.status_code,
                "detected_ats": "ashby",
                "detected_slug_or_url": slug,
                "job_count": job_count,
                "final_url": url,
                "failure_reason": "",
            }
        reason = f"HTTP {resp.status_code} from Ashby API (slug may be wrong or migrated)"
        logger.warning(f"[FAIL]  {company} (ashby:{slug}) -> {reason}")
        return {
            "verification_status": "failed",
            "http_status": resp.status_code,
            "detected_ats": "",
            "detected_slug_or_url": "",
            "job_count": "",
            "final_url": resp.url,
            "failure_reason": reason,
        }
    except requests.exceptions.RequestException as e:
        reason = f"RequestException: {type(e).__name__}: {e}"
        logger.error(f"[ERROR] {company} (ashby:{slug}) -> {reason}")
        return {
            "verification_status": "error",
            "http_status": "",
            "detected_ats": "",
            "detected_slug_or_url": "",
            "job_count": "",
            "final_url": url,
            "failure_reason": reason,
        }
    except ValueError as e:
        reason = f"Invalid JSON response: {e}"
        logger.error(f"[ERROR] {company} (ashby:{slug}) -> {reason}")
        return {
            "verification_status": "error",
            "http_status": 200,
            "detected_ats": "",
            "detected_slug_or_url": "",
            "job_count": "",
            "final_url": url,
            "failure_reason": reason,
        }


def probe_lever(slug: str, logger: logging.Logger, company: str) -> dict:
    url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        if resp.status_code == 200:
            data = resp.json()
            job_count = len(data) if isinstance(data, list) else 0
            logger.info(f"[OK]    {company} (lever:{slug}) -> {job_count} jobs")
            return {
                "verification_status": "verified",
                "http_status": resp.status_code,
                "detected_ats": "lever",
                "detected_slug_or_url": slug,
                "job_count": job_count,
                "final_url": url,
                "failure_reason": "",
            }
        reason = f"HTTP {resp.status_code} from Lever API"
        logger.warning(f"[FAIL]  {company} (lever:{slug}) -> {reason}")
        return {
            "verification_status": "failed",
            "http_status": resp.status_code,
            "detected_ats": "",
            "detected_slug_or_url": "",
            "job_count": "",
            "final_url": resp.url,
            "failure_reason": reason,
        }
    except requests.exceptions.RequestException as e:
        reason = f"RequestException: {type(e).__name__}: {e}"
        logger.error(f"[ERROR] {company} (lever:{slug}) -> {reason}")
        return {
            "verification_status": "error",
            "http_status": "",
            "detected_ats": "",
            "detected_slug_or_url": "",
            "job_count": "",
            "final_url": url,
            "failure_reason": reason,
        }


def probe_portal_or_workday(
    company: str, ats_type: str, url: str, logger: logging.Logger
) -> dict:
    if not url.startswith(("http://", "https://")):
        reason = f"Invalid URL scheme: '{url}'"
        logger.error(f"[ERROR] {company} ({ats_type}) -> {reason}")
        return {
            "verification_status": "failed",
            "http_status": "",
            "detected_ats": "",
            "detected_slug_or_url": "",
            "job_count": "",
            "final_url": url,
            "failure_reason": reason,
        }

    try:
        resp = requests.get(
            url, headers=HEADERS, timeout=REQUEST_TIMEOUT, allow_redirects=True
        )
        final_url = resp.url

        # 1) Check redirect destination URL first
        ats_hit = detect_ats_in_text(final_url)
        # 2) If not in URL, scan first 250 KB of HTML for embedded ATS links
        if not ats_hit and resp.status_code == 200:
            ats_hit = detect_ats_in_text(resp.text[:250_000])

        if resp.status_code >= 400:
            reason = (
                f"HTTP {resp.status_code} at {final_url} "
                "(possible bot protection/403, broken URL, or auth wall)"
            )
            logger.warning(f"[FAIL]  {company} ({ats_type}) -> {reason}")
            return {
                "verification_status": "failed",
                "http_status": resp.status_code,
                "detected_ats": ats_hit[0] if ats_hit else "",
                "detected_slug_or_url": ats_hit[1] if ats_hit else "",
                "job_count": "",
                "final_url": final_url,
                "failure_reason": reason,
            }

        if ats_hit:
            det_ats, det_val = ats_hit
            status = (
                "verified"
                if det_ats == ats_type
                else f"reclassify_to_{det_ats}"
            )
            logger.info(
                f"[ATS]   {company} ({ats_type}) -> detected {det_ats}:{det_val} (final: {final_url})"
            )
            return {
                "verification_status": status,
                "http_status": resp.status_code,
                "detected_ats": det_ats,
                "detected_slug_or_url": det_val,
                "job_count": "",
                "final_url": final_url,
                "failure_reason": "",
            }

        logger.info(
            f"[OK]    {company} ({ats_type}) -> reachable ({resp.status_code}), no public ATS link found in HTML"
        )
        return {
            "verification_status": "portal_reachable_no_ats_detected",
            "http_status": resp.status_code,
            "detected_ats": "portal",
            "detected_slug_or_url": final_url,
            "job_count": "",
            "final_url": final_url,
            "failure_reason": "",
        }

    except requests.exceptions.SSLError as e:
        reason = f"SSLError: {e}"
        logger.error(f"[ERROR] {company} ({ats_type}) -> {reason}")
    except requests.exceptions.Timeout:
        reason = f"Timeout after {REQUEST_TIMEOUT}s"
        logger.error(f"[ERROR] {company} ({ats_type}) -> {reason}")
    except requests.exceptions.ConnectionError as e:
        reason = f"ConnectionError (DNS/refused/reset): {e}"
        logger.error(f"[ERROR] {company} ({ats_type}) -> {reason}")
    except requests.exceptions.RequestException as e:
        reason = f"RequestException: {type(e).__name__}: {e}"
        logger.error(f"[ERROR] {company} ({ats_type}) -> {reason}")

    return {
        "verification_status": "error",
        "http_status": "",
        "detected_ats": "",
        "detected_slug_or_url": "",
        "job_count": "",
        "final_url": url,
        "failure_reason": reason,
    }


def verify_row(row: Dict[str, str], logger: logging.Logger) -> Dict[str, str]:
    company = row["company"].strip()
    ats_type = row["ats_type"].strip().lower()
    slug_or_url = row["slug_or_url"].strip()

    logger.debug(f"Checking {company} | ats_type={ats_type} | target={slug_or_url}")

    if ats_type == "greenhouse":
        res = probe_greenhouse(slug_or_url, logger, company)
    elif ats_type == "ashby":
        res = probe_ashby(slug_or_url, logger, company)
    elif ats_type == "lever":
        res = probe_lever(slug_or_url, logger, company)
    elif ats_type in ("portal", "workday"):
        res = probe_portal_or_workday(company, ats_type, slug_or_url, logger)
    else:
        reason = f"Unsupported ats_type '{ats_type}'"
        logger.warning(f"[SKIP]  {company} -> {reason}")
        res = {
            "verification_status": "skipped",
            "http_status": "",
            "detected_ats": "",
            "detected_slug_or_url": "",
            "job_count": "",
            "final_url": slug_or_url,
            "failure_reason": reason,
        }

    out = dict(row)
    out.update(res)
    return out


def main() -> None:
    print(f"Starting verification of company sources using input file: {INPUT_CSV}")
    logger = setup_logging()

    if not INPUT_CSV.exists():
        logger.critical(f"Input file not found: {INPUT_CSV.resolve()}")
        sys.exit(1)

    start = time.time()
    with INPUT_CSV.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    logger.info(f"Loaded {len(rows)} rows from {INPUT_CSV}")

    results = []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {executor.submit(verify_row, row, logger): row["company"] for row in rows}
        for future in as_completed(futures):
            results.append(future.result())

    # Preserve original input order
    order = {r["company"]: idx for idx, r in enumerate(rows)}
    results.sort(key=lambda r: order.get(r["company"], 999999))

    fieldnames = [
        "company",
        "ats_type",
        "slug_or_url",
        "enabled",
        "verification_status",
        "http_status",
        "detected_ats",
        "detected_slug_or_url",
        "job_count",
        "final_url",
        "failure_reason",
    ]
    with OUTPUT_CSV.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(results)

    # Summary stats
    counts: Dict[str, int] = {}
    for r in results:
        st = r["verification_status"]
        counts[st] = counts.get(st, 0) + 1

    elapsed = time.time() - start
    logger.info(f"Done in {elapsed:.1f}s. Output saved to {OUTPUT_CSV}")
    logger.info(f"Detailed logs saved to {LOG_FILE}")
    logger.info("Summary breakdown:")
    for k, v in sorted(counts.items(), key=lambda x: -x[1]):
        logger.info(f"  {k}: {v}")


if __name__ == "__main__":
    main()
