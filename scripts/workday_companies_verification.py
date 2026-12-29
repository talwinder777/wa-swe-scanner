# The script checks if the compnaies listed here are using workday as jobboards or not. There are companies that use just workday and some companies that do the application
# from their own portal but still rely on Workday for job postings. For example NVIDIA, credit acceptance uses only workday but Circle uses both its own portal and the workday.
# In case of circle though  we get the date posted from the workday, the job id on the portal and the workday are same - so most like the company is using some kind of inline widget
# of workday on their own site. 
import csv
import re
import time
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse

import requests

ENTRIES = [
    # 11 already marked as workday
    ("NVIDIA", "workday", "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite"), # uses workday only
    ("Credit Acceptance", "workday", "https://creditacceptance.wd5.myworkdayjobs.com/Credit_Acceptance"), # uses workday only
    ("F5", "workday", "https://ffive.wd5.myworkdayjobs.com/f5jobs"), # uses workday only
    ("CrowdStrike", "workday", "https://crowdstrike.wd5.myworkdayjobs.com/crowdstrikecareers"), # uses workday only
    ("Expedia Group", "workday", "https://expedia.wd108.myworkdayjobs.com/en-US/search/introduceYourself"), # uses workday only
    ("T-Mobile", "workday", "https://tmobile.wd1.myworkdayjobs.com/External"), # uses both its own portal and workday, both have date posted, can use workday as date posted and job id match
    ("Nordstrom Technology", "workday", "https://nordstrom.wd501.myworkdayjobs.com/nordstrom_careers"), # uses both its own portal (PORTAL APPLICATION DOESN'T REDIRECT TO WORKDAY) and workday, can rely on workday for job ids and date posted. 
    ("GE Vernova", "workday", "https://gevernova.wd5.myworkdayjobs.com/Vernova_ExternalSite"), # use both its own portal and workday, can rely on workday for job ids and date posted
    ("Workday", "workday", "https://workday.wd5.myworkdayjobs.com/Workday/"), # use workday only
    ("Boeing", "workday", "https://boeing.wd1.myworkdayjobs.com/en-US/EXTERNAL_CAREERS"), # dont need to worry, as it takes green cards or us citizens only
    ("Tempus AI", "workday", "https://tempus.wd5.myworkdayjobs.com/Tempus_Careers"), # uses workday only
    # 12 marked as portal in CSV, suspected Workday
    ("Salesforce / Tableau", "portal", "https://salesforce.wd12.myworkdayjobs.com/External_Career_Site"), # used both its own portal and workday, but can rely on workday for job ids and date posted
    ("Adobe", "portal", "https://adobe.wd5.myworkdayjobs.com/external_experienced"), # used both its own portal and workday, but can rely on workday for job ids and date posted
    ("PayPal", "portal", "https://paypal.wd1.myworkdayjobs.com/en-US/jobs"), # used both its own portal (PORTAL APPLICATION DOESN'T REDIRECT TO WORKDAY) and workday, but can rely on workday for job ids and date posted
    ("Intel", "portal", "https://intel.wd1.myworkdayjobs.com/External"), # uses workday only
    ("Snap Inc.", "portal", "https://snapchat.wd1.myworkdayjobs.com/snap"), # uses workday only
    ("Remitly", "portal", "https://remitly.wd5.myworkdayjobs.com/en-US/Remitly_Careers"), # uses workday only
    ("Avalara", "portal", "https://avalara.wd1.myworkdayjobs.com/avalara_careers"), # uses workday only
    ("Circle", "portal", "https://circle.wd1.myworkdayjobs.com/Circle"), # uses both its own portal and workday, but can rely on workday as job ids are same and workday provide date
    ("Zillow", "portal", "https://zillow.wd5.myworkdayjobs.com/en-US/Zillow_Group_External"), # uses workday only
    ("Disney (ESPN / Streaming)", "portal", "https://disney.wd5.myworkdayjobs.com/en-US/disneycareer"), # DISNEY HAS MISMATCH OF OPENING BETWEEN PORTAL AND WORKDAY. NEED TO USE PORTAL (CUSTOM SOLUTION TO APPLY FOR FRESH OPENIGNS)
    ("Hulu / Disney Streaming", "portal", "https://disney.wd5.myworkdayjobs.com/en-US/disneycareer"), # same as disney
    ("Seagen / Pfizer", "portal", "https://pfizer.wd1.myworkdayjobs.com/PfizerCareers"), # uses workday only
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

WORKDAY_MARKERS = (
    "myworkdayjobs.com",
    "myworkday.com",
    "workdaycdn.com",
    "wd-cxs",
    "wday/cxs",
)


@dataclass
class CheckResult:
    company: str
    csv_ats: str
    url: str
    status: Optional[int]
    final_url: str
    url_is_workday: bool
    html_has_workday: bool
    cxs_status: Optional[int]
    cxs_total: Optional[int]
    verdict: str
    error: str = ""


def parse_workday_cxs_url(url: str) -> Optional[str]:
    """Extract https://{host}/wday/cxs/{tenant}/{site}/jobs if URL matches myworkdayjobs."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if "myworkdayjobs.com" not in host:
        return None

    parts = [p for p in parsed.path.split("/") if p]
    if not parts:
        return None

    # Strip optional locale prefix like en-US
    if re.fullmatch(r"[a-z]{2}(?:-[A-Z]{2})?", parts[0]):
        parts = parts[1:]

    # Strip optional /search or /job/... suffixes
    if "search" in parts:
        parts = parts[: parts.index("search")]
    if "job" in parts:
        parts = parts[: parts.index("job")]

    if not parts:
        return None

    tenant = host.split(".")[0]
    site = parts[0]
    return f"https://{host}/wday/cxs/{tenant}/{site}/jobs"


def check_entry(session: requests.Session, company: str, csv_ats: str, url: str) -> CheckResult:
    status = None
    final_url = url
    html_has_workday = False
    cxs_status = None
    cxs_total = None
    error = ""

    try:
        resp = session.get(url, headers=HEADERS, timeout=20, allow_redirects=True)
        status = resp.status_code
        final_url = resp.url
        body = resp.text.lower()
        html_has_workday = any(m in body for m in WORKDAY_MARKERS)
    except requests.RequestException as exc:
        error = str(exc)

    parsed_final = urlparse(final_url)
    url_is_workday = (
        "myworkdayjobs.com" in parsed_final.netloc.lower()
        or "workday.com" in parsed_final.netloc.lower()
    )

    cxs_url = parse_workday_cxs_url(final_url) or parse_workday_cxs_url(url)
    if cxs_url:
        try:
            cxs_resp = session.post(
                cxs_url,
                json={"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""},
                headers={
                    "User-Agent": HEADERS["User-Agent"],
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                },
                timeout=20,
            )
            cxs_status = cxs_resp.status_code
            if cxs_resp.ok:
                data = cxs_resp.json()
                cxs_total = data.get("total")
        except Exception as exc:
            error = (error + " | " if error else "") + f"cxs: {exc}"

    if url_is_workday and (cxs_total is not None or status in (200, 403, 422)):
        verdict = "CONFIRMED_WORKDAY"
    elif html_has_workday:
        verdict = "LIKELY_WORKDAY_EMBED_OR_REDIRECT"
    elif error and status is None:
        verdict = "ERROR_CHECK_MANUALLY"
    else:
        verdict = "NOT_CONFIRMED_WORKDAY"

    return CheckResult(
        company=company,
        csv_ats=csv_ats,
        url=url,
        status=status,
        final_url=final_url,
        url_is_workday=url_is_workday,
        html_has_workday=html_has_workday,
        cxs_status=cxs_status,
        cxs_total=cxs_total,
        verdict=verdict,
        error=error,
    )


def main() -> None:
    results = []
    with requests.Session() as session:
        for company, csv_ats, url in ENTRIES:
            res = check_entry(session, company, csv_ats, url)
            results.append(res)
            print(
                f"{res.verdict:30s} | {res.company:26s} | "
                f"HTTP={str(res.status):4s} | CXS={str(res.cxs_status):4s} "
                f"(total={res.cxs_total}) | {res.final_url}"
            )
            time.sleep(0.5)

    with open("workday_verification.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow([
            "company", "csv_ats", "url", "status", "final_url",
            "url_is_workday", "html_has_workday", "cxs_status",
            "cxs_total", "verdict", "error",
        ])
        for r in results:
            writer.writerow([
                r.company, r.csv_ats, r.url, r.status, r.final_url,
                r.url_is_workday, r.html_has_workday, r.cxs_status,
                r.cxs_total, r.verdict, r.error,
            ])

    confirmed = sum(1 for r in results if r.verdict.startswith("CONFIRMED") or r.verdict.startswith("LIKELY"))
    print(f"\nConfirmed/Likely Workday: {confirmed}/{len(results)} (saved workday_verification.csv)")


if __name__ == "__main__":
    main()
