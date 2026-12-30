"""Test Workday US scan + same-day SWE prefilter for a couple of companies.

Test-only script; does not touch production fetcher, CSV, DB, or Ollama.

Usage:
    python scripts/test_workday_recent.py
    python scripts/test_workday_recent.py --companies NVIDIA "Salesforce / Tableau" --details swe-today
    python scripts/test_workday_recent.py --companies NVIDIA --details none
"""

import argparse
import re
import sys
import time
from collections import Counter
from datetime import date, datetime, timezone
from urllib.parse import urlparse

import requests

try:
    from workday_companies_verification import ENTRIES
except ImportError:
    from scripts.workday_companies_verification import ENTRIES

LOCALE_RE = re.compile(r"^[a-z]{2}(?:-[A-Z]{2})?$")
US_DESCRIPTOR_RE = re.compile(r"^(united states|united states of america|usa|us)$", re.I)

SWE_TITLE_INCLUDE = re.compile(
    r"\b(software|sde|swe|developer|programmer|engineer|engineering|"
    r"site reliability|sre|devops|platform|infrastructure|cloud|"
    r"backend|back-end|frontend|front-end|full[- ]stack|ios|android|"
    r"macos|embedded|firmware|kernel|compiler|security|"
    r"machine learning|ml|ai|data engineer)\b",
    re.I,
)
SWE_TITLE_EXCLUDE = re.compile(
    r"\b(designer|recruiter|manager|director|specialist|merchandis\w*|"
    r"marketing|sales|accountant|finance|legal|counsel|producer|artist|"
    r"editor|writer|scientist|analyst|program manager)\b",
    re.I,
)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Content-Type": "application/json",
}


def parse_workday_url(url: str) -> tuple[str, str, str]:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    tenant = host.split(".")[0]
    parts = [p for p in parsed.path.split("/") if p]
    if parts and LOCALE_RE.fullmatch(parts[0]):
        parts = parts[1:]
    site = parts[0]
    return host, tenant, site


def find_facet_value(facets, predicate):
    if not facets:
        return None
    for facet in facets:
        if not isinstance(facet, dict):
            continue
        facet_param = facet.get("facetParameter")
        if facet_param:
            for value in facet.get("values") or []:
                if not isinstance(value, dict):
                    continue
                descriptor = value.get("descriptor") or value.get("name") or ""
                value_id = value.get("id")
                if value_id and predicate(descriptor):
                    return facet_param, value_id, descriptor
        nested = find_facet_value(facet.get("values"), predicate)
        if nested:
            return nested
    return None


def is_swe_title(title: str) -> bool:
    return bool(SWE_TITLE_INCLUDE.search(title)) and not bool(
        SWE_TITLE_EXCLUDE.search(title)
    )


def post_jobs(session, base, applied_facets, offset):
    body = {
        "appliedFacets": applied_facets,
        "limit": 20,
        "offset": offset,
        "searchText": "",
    }
    return session.post(f"{base}/jobs", json=body, timeout=20)


def scan_company(session, company, url, *, sleep_s: float, max_pages: int):
    host, tenant, site = parse_workday_url(url)
    cxs_base = f"https://{host}/wday/cxs/{tenant}/{site}"
    clean_url = f"https://{host}/{site}"

    t0 = time.perf_counter()
    first = post_jobs(session, cxs_base, {}, 0)
    first.raise_for_status()
    first_data = first.json()
    list_requests = 1

    us_facet = find_facet_value(
        first_data.get("facets"),
        lambda d: bool(US_DESCRIPTOR_RE.fullmatch(d.strip())),
    )
    if us_facet:
        facet_param, facet_id, _ = us_facet
        applied = {facet_param: [facet_id]}
        first_us = post_jobs(session, cxs_base, applied, 0)
        first_us.raise_for_status()
        first_us_data = first_us.json()
        list_requests += 1
    else:
        applied = {}
        first_us_data = first_data

    postings = []

    def collect(page_data):
        batch = page_data.get("jobPostings") or []
        for p in batch:
            p["_page"] = len(postings) // 20 + 1
        postings.extend(batch)
        return len(batch)

    collect(first_us_data)
    us_total_reported = first_us_data.get("total")

    page = 1
    while page < max_pages:
        offset = page * 20
        resp = post_jobs(session, cxs_base, applied, offset)
        list_requests += 1
        if resp.status_code != 200:
            print(f"  [WARN] page {page + 1} offset {offset}: HTTP {resp.status_code}")
            break
        data = resp.json()
        count = collect(data)
        if count == 0:
            break
        if count < 20:
            break
        page += 1
        if sleep_s:
            time.sleep(sleep_s)

    list_elapsed = time.perf_counter() - t0
    return {
        "company": company,
        "clean_url": clean_url,
        "cxs_base": cxs_base,
        "host": host,
        "tenant": tenant,
        "site": site,
        "us_facet": us_facet,
        "us_total_reported": us_total_reported,
        "postings": postings,
        "pages": (len(postings) + 19) // 20,
        "list_requests": list_requests,
        "list_elapsed": list_elapsed,
        "applied": applied,
    }


def fetch_detail(session, cxs_base, external_path):
    path = external_path if external_path.startswith("/") else "/" + external_path
    resp = session.get(f"{cxs_base}{path}", timeout=20)
    resp.raise_for_status()
    return (resp.json() or {}).get("jobPostingInfo") or {}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--companies",
        nargs="*",
        default=["NVIDIA", "Salesforce / Tableau"],
    )
    parser.add_argument("--sleep", type=float, default=0.1)
    parser.add_argument("--max-pages", type=int, default=200)
    parser.add_argument(
        "--details",
        choices=("none", "swe-today", "today"),
        default="swe-today",
    )
    args = parser.parse_args()

    url_by_company = {company: url for company, _ats, url in ENTRIES}
    today = datetime.now(timezone.utc).date()
    print(f"UTC today: {today}")
    print(
        f"Companies: {args.companies} | detail mode: {args.details} | "
        f"list sleep: {args.sleep}s\n"
    )

    session = requests.Session()
    session.headers.update(HEADERS)

    grand = {"list_requests": 0, "list_elapsed": 0.0, "same_day": 0, "swe_same_day": 0}

    for company in args.companies:
        url = url_by_company[company]
        print(f"=== {company} ===")
        res = scan_company(
            session,
            company,
            url,
            sleep_s=args.sleep,
            max_pages=args.max_pages,
        )
        postings = res["postings"]
        posted_counts = Counter(p.get("postedOn", "?") for p in postings)
        today_postings = [p for p in postings if p.get("postedOn") == "Posted Today"]
        yesterday_postings = [p for p in postings if p.get("postedOn") == "Posted Yesterday"]
        swe_today = [p for p in today_postings if is_swe_title(p.get("title", ""))]
        swe_yesterday = [p for p in yesterday_postings if is_swe_title(p.get("title", ""))]

        print(f"  clean_url: {res['clean_url']}")
        print(
            f"  US facet:  {res['us_facet']} | reported_total={res['us_total_reported']}"
        )
        print(
            f"  scan:      postings={len(postings)} pages={res['pages']} "
            f"requests={res['list_requests']} elapsed={res['list_elapsed']:.2f}s"
        )
        print(
            "  postedOn:  "
            + ", ".join(f"{k}={v}" for k, v in posted_counts.most_common(10))
        )
        print(
            f"  Today:     all={len(today_postings)} "
            f"SWE-title={len(swe_today)}"
        )
        print(
            f"  Yesterday: all={len(yesterday_postings)} "
            f"SWE-title={len(swe_yesterday)}"
        )
        print(f"  Today titles (all={len(today_postings)}, SWE-title={len(swe_today)}):")
        for p in today_postings:
            title = p.get("title", "")
            keep = is_swe_title(title)
            marker = "KEEP" if keep else "DROP"
            print(
                f"    [{marker}] {title} | {p.get('locationsText')}"
            )

        print(
            f"  Yesterday titles (all={len(yesterday_postings)}, "
            f"SWE-title={len(swe_yesterday)}):"
        )
        for p in yesterday_postings:
            title = p.get("title", "")
            keep = is_swe_title(title)
            marker = "KEEP" if keep else "DROP"
            print(
                f"    [{marker}] {title} | {p.get('locationsText')}"
            )

        grand["list_requests"] += res["list_requests"]
        grand["list_elapsed"] += res["list_elapsed"]
        grand["same_day"] += len(today_postings)
        grand["swe_same_day"] += len(swe_today)

        if args.details != "none":
            if args.details == "today":
                to_fetch = today_postings
            else:
                to_fetch = swe_today

            t0 = time.perf_counter()
            fetched = 0
            start_dates = Counter()
            countries = Counter()
            desc_lens = []
            detail_errors = []
            for p in to_fetch:
                try:
                    info = fetch_detail(session, res["cxs_base"], p.get("externalPath") or "")
                    fetched += 1
                    start_dates[str(info.get("startDate"))] += 1
                    country = info.get("country")
                    if isinstance(country, dict):
                        countries[country.get("descriptor") or "?"] += 1
                    else:
                        countries[str(country)] += 1
                    desc_lens.append(len(info.get("jobDescription") or ""))
                    if args.sleep:
                        time.sleep(args.sleep)
                except Exception as exc:
                    detail_errors.append(f"{p.get('title')}: {exc}")
            detail_elapsed = time.perf_counter() - t0
            avg_desc = sum(desc_lens) / len(desc_lens) if desc_lens else 0
            print(
                f"  details:   fetched={fetched}/{len(to_fetch)} "
                f"elapsed={detail_elapsed:.2f}s errors={len(detail_errors)}"
            )
            print(f"  startDate: {dict(start_dates)}")
            print(f"  country:   {dict(countries)}")
            if desc_lens:
                print(
                    f"  desc len:  min={min(desc_lens)} avg={avg_desc:.0f} "
                    f"max={max(desc_lens)}"
                )
            if detail_errors:
                print(f"  detail errors sample: {detail_errors[:3]}")
        print()

    print(
        f"GRAND TOTAL: list_requests={grand['list_requests']} "
        f"list_elapsed={grand['list_elapsed']:.2f}s "
        f"today_all={grand['same_day']} today_swe={grand['swe_same_day']}"
    )


if __name__ == "__main__":
    main()
