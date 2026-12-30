"""Probe public Workday CXS job-list/detail endpoints.

Read-only probe for Workday companies in workday_companies_verification.py.
Does not touch data/jobs.db or the production fetcher.

Usage:
    python scripts/probe_workday_api.py
    python scripts/probe_workday_api.py --companies NVIDIA F5 Expedia Group
    python scripts/probe_workday_api.py --scan-pages 50 --companies F5 Expedia Group
"""

import argparse
import re
import sys
import time
from collections import Counter
from urllib.parse import urlparse

import requests

try:
    from workday_companies_verification import ENTRIES
except ImportError:  # allow running from a different working directory
    from scripts.workday_companies_verification import ENTRIES

EXCLUDED_COMPANIES = {"Disney (ESPN / Streaming)", "Hulu / Disney Streaming"}
LOCALE_RE = re.compile(r"^[a-z]{2}(?:-[A-Z]{2})?$")
US_DESCRIPTOR_RE = re.compile(r"^(united states|united states of america|usa|us)$", re.I)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Content-Type": "application/json",
}


def parse_workday_url(url: str) -> tuple[str, str, str]:
    """Return (host, tenant, site) from a myworkdayjobs.com career-site URL."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if "myworkdayjobs.com" not in host:
        raise ValueError(f"not a Workday myworkdayjobs host: {url}")

    tenant = host.split(".")[0]
    parts = [p for p in parsed.path.split("/") if p]
    if parts and LOCALE_RE.fullmatch(parts[0]):
        parts = parts[1:]
    if not parts:
        raise ValueError(f"could not find site segment in URL: {url}")

    site = parts[0]
    return host, tenant, site


def jobs_url(host: str, tenant: str, site: str) -> str:
    return f"https://{host}/wday/cxs/{tenant}/{site}/jobs"


def detail_url(host: str, tenant: str, site: str, external_path: str) -> str:
    if not external_path.startswith("/"):
        external_path = "/" + external_path
    return f"https://{host}/wday/cxs/{tenant}/{site}{external_path}"


def post_jobs(
    session: requests.Session,
    host: str,
    tenant: str,
    site: str,
    *,
    offset: int = 0,
    limit: int = 20,
    applied_facets: dict | None = None,
    search_text: str = "",
) -> requests.Response:
    body = {
        "appliedFacets": applied_facets or {},
        "limit": limit,
        "offset": offset,
        "searchText": search_text,
    }
    return session.post(jobs_url(host, tenant, site), json=body, timeout=20)


def find_facet_value(facets, predicate):
    """Recursively search facets for a value matching predicate(descriptor).

    Returns (facetParameter, value_id, descriptor) or None.
    """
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


def summary_posted_on(job_postings: list[dict]) -> str:
    counts = Counter(j.get("postedOn", "?") for j in job_postings)
    return ", ".join(f"{k}={v}" for k, v in counts.most_common())


def probe_company(
    session: requests.Session,
    company: str,
    url: str,
    *,
    scan_pages: int = 1,
    detail_samples: int = 1,
) -> dict:
    result = {
        "company": company,
        "source_url": url,
        "host": None,
        "tenant": None,
        "site": None,
        "clean_url": None,
        "page1_status": None,
        "total": None,
        "page1_count": 0,
        "us_facet": None,
        "us_status": None,
        "us_total": None,
        "us_page1_count": 0,
        "page1_posted_on": "",
        "us_page1_posted_on": "",
        "detail": None,
        "scan": None,
        "error": "",
    }
    try:
        host, tenant, site = parse_workday_url(url)
        result.update(
            host=host,
            tenant=tenant,
            site=site,
            clean_url=f"https://{host}/{site}",
        )

        resp = post_jobs(session, host, tenant, site, offset=0, limit=20)
        result["page1_status"] = resp.status_code
        if resp.status_code != 200:
            result["error"] = resp.text[:160].replace("\n", " ")
            return result

        data = resp.json()
        job_postings = data.get("jobPostings") or []
        result["total"] = data.get("total")
        result["page1_count"] = len(job_postings)
        result["page1_posted_on"] = summary_posted_on(job_postings)

        us_facet = find_facet_value(
            data.get("facets"), lambda d: bool(US_DESCRIPTOR_RE.fullmatch(d.strip()))
        )
        target_postings = job_postings
        if us_facet:
            facet_param, facet_id, facet_desc = us_facet
            result["us_facet"] = f"{facet_param}:{facet_id}:{facet_desc}"
            us_resp = post_jobs(
                session,
                host,
                tenant,
                site,
                offset=0,
                limit=20,
                applied_facets={facet_param: [facet_id]},
            )
            result["us_status"] = us_resp.status_code
            if us_resp.status_code == 200:
                us_data = us_resp.json()
                us_postings = us_data.get("jobPostings") or []
                result["us_total"] = us_data.get("total")
                result["us_page1_count"] = len(us_postings)
                result["us_page1_posted_on"] = summary_posted_on(us_postings)
                if us_postings:
                    target_postings = us_postings
            else:
                result["error"] = f"US facet failed: {us_resp.text[:120]}"

        # Inspect 1-2 detail responses to see exact date/description fields
        details = []
        for posting in target_postings[:detail_samples]:
            path = posting.get("externalPath") or ""
            if not path:
                continue
            det_resp = session.get(detail_url(host, tenant, site, path), timeout=20)
            if det_resp.status_code != 200:
                details.append({
                    "externalPath": path,
                    "status": det_resp.status_code,
                    "error": det_resp.text[:120],
                })
                continue
            info = (det_resp.json() or {}).get("jobPostingInfo") or {}
            details.append({
                "externalPath": path,
                "status": det_resp.status_code,
                "title": info.get("title"),
                "postedOn": info.get("postedOn"),
                "startDate": info.get("startDate"),
                "jobReqId": info.get("jobReqId"),
                "location": info.get("location"),
                "country": info.get("country"),
                "description_len": len(info.get("jobDescription") or ""),
                "externalUrl": info.get("externalUrl"),
                "field_keys": sorted(info.keys()),
            })
            time.sleep(0.15)
        result["detail"] = details

        if scan_pages and scan_pages > 0 and result["us_status"] == 200:
            facet_param, facet_id, _ = (
                tuple(result["us_facet"].split(":", 2)) if result["us_facet"] else (None, None, None)
            )
            applied = {facet_param: [facet_id]} if facet_param else {}
            posted_counts = Counter()
            total_seen = 0
            pages_scanned = 0
            for page_idx in range(scan_pages):
                offset = page_idx * 20
                page_resp = post_jobs(
                    session,
                    host,
                    tenant,
                    site,
                    offset=offset,
                    limit=20,
                    applied_facets=applied,
                )
                if page_resp.status_code != 200:
                    result["scan"] = {
                        "error": f"page {page_idx + 1} offset {offset}: HTTP {page_resp.status_code}",
                        "pages_scanned": pages_scanned,
                        "total_seen": total_seen,
                        "posted_on": dict(posted_counts),
                    }
                    break
                page_data = page_resp.json()
                postings = page_data.get("jobPostings") or []
                if not postings:
                    break
                pages_scanned += 1
                total_seen += len(postings)
                posted_counts.update(p.get("postedOn", "?") for p in postings)
                if len(postings) < 20:
                    break
                time.sleep(0.15)
            else:
                page_idx = scan_pages - 1

            if result["scan"] is None:
                result["scan"] = {
                    "pages_scanned": pages_scanned,
                    "total_seen": total_seen,
                    "posted_on": dict(posted_counts),
                }
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--companies",
        nargs="*",
        help="Only probe these company names (exact match from verification ENTRIES)",
    )
    parser.add_argument(
        "--scan-pages",
        type=int,
        default=1,
        help="Number of US-filtered list pages to scan per company (default: 1)",
    )
    parser.add_argument(
        "--detail-samples",
        type=int,
        default=1,
        help="How many jobs per company to fetch details for (default: 1)",
    )
    parser.add_argument(
        "--include-excluded",
        action="store_true",
        help="Also probe Disney/Hulu (excluded by default)",
    )
    args = parser.parse_args()

    entries = [
        e for e in ENTRIES
        if args.include_excluded or e[0] not in EXCLUDED_COMPANIES
    ]
    if args.companies:
        wanted = set(args.companies)
        entries = [e for e in entries if e[0] in wanted]

    print(f"Probing {len(entries)} Workday companies...\n")
    session = requests.Session()
    session.headers.update(HEADERS)

    results = []
    for company, _csv_ats, url in entries:
        res = probe_company(
            session,
            company,
            url,
            scan_pages=args.scan_pages,
            detail_samples=args.detail_samples,
        )
        results.append(res)

        print(f"=== {company} ===")
        print(f"  clean_url:     {res['clean_url']}")
        print(
            f"  list:          HTTP={res['page1_status']} total={res['total']} "
            f"page1={res['page1_count']} postedOn=[{res['page1_posted_on']}]"
        )
        if res["us_facet"]:
            print(
                f"  US facet:      {res['us_facet']} HTTP={res['us_status']} "
                f"total={res['us_total']} page1={res['us_page1_count']} "
                f"postedOn=[{res['us_page1_posted_on']}]"
            )
        else:
            print("  US facet:      NOT FOUND")
        if res["detail"]:
            for d in res["detail"]:
                print(
                    "  detail:        "
                    f"status={d.get('status')} startDate={d.get('startDate')} "
                    f"postedOn={d.get('postedOn')} reqId={d.get('jobReqId')} "
                    f"desc_len={d.get('description_len')} loc={d.get('location')} "
                    f"country={d.get('country')}"
                )
        if res["scan"]:
            print(f"  scan:          {res['scan']}")
        if res["error"]:
            print(f"  ERROR:         {res['error']}")
        print()
        time.sleep(0.15)

    failures = [r for r in results if r["page1_status"] != 200]
    no_us = [r for r in results if r["page1_status"] == 200 and not r["us_facet"]]
    print(
        f"Done: {len(results) - len(failures)}/{len(results)} list endpoints OK; "
        f"{len(no_us)} missing US facet; errors={len(failures)}"
    )
    if failures:
        print("Failures:", ", ".join(r["company"] for r in failures))
    if no_us:
        print("No US facet:", ", ".join(r["company"] for r in no_us))


if __name__ == "__main__":
    main()
