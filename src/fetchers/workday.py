import html
import math
import re
import time
from datetime import date, datetime, timedelta
from urllib.parse import urlparse

import httpx

LIST_LIMIT = 20
MAX_PAGES = 250
REQUEST_SLEEP = 0.1

LOCALE_RE = re.compile(r"^[a-z]{2}(?:-[A-Z]{2})?$")
US_DESCRIPTOR_RE = re.compile(
    r"^(united states|united states of america|usa|us)$", re.I
)
GENERIC_LOCATION_RE = re.compile(r"^\d+\s+Locations?$", re.I)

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


def strip_html(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(text))).strip()


def parse_workday_url(slug: str) -> tuple[str, str, str]:
    """Return (host, tenant, site) from a myworkdayjobs.com career-site URL."""
    parsed = urlparse(slug)
    host = parsed.netloc.lower()
    if "myworkdayjobs.com" not in host:
        raise ValueError(f"not a Workday myworkdayjobs URL: {slug}")

    tenant = host.split(".")[0]
    parts = [p for p in parsed.path.split("/") if p]
    if parts and LOCALE_RE.fullmatch(parts[0]):
        parts = parts[1:]
    if not parts:
        raise ValueError(f"could not find Workday site segment in URL: {slug}")

    return host, tenant, parts[0]


def is_swe_title(title: str) -> bool:
    return bool(SWE_TITLE_INCLUDE.search(title)) and not bool(
        SWE_TITLE_EXCLUDE.search(title)
    )


def _posted_days_ago(posted_on: str | None) -> int | None:
    text = (posted_on or "").strip()
    if text == "Posted Today":
        return 0
    if text == "Posted Yesterday":
        return 1
    if text.startswith("Posted 30+"):
        return 30
    match = re.match(r"Posted (\d+) Days? Ago", text)
    if match:
        return int(match.group(1))
    return None


def _parse_start_date(value) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _find_facet_value(facets, predicate):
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
        nested = _find_facet_value(facet.get("values"), predicate)
        if nested:
            return nested
    return None


def _is_us_detail(info: dict, posting: dict) -> bool:
    """Best-effort US check from detail country; keep unknown-location jobs."""
    countries = []
    for source in (
        info.get("country"),
        (info.get("jobRequisitionLocation") or {}).get("country")
        if isinstance(info.get("jobRequisitionLocation"), dict)
        else None,
    ):
        if isinstance(source, dict):
            for key in ("descriptor", "alpha2Code"):
                value = source.get(key)
                if value:
                    countries.append(str(value))
        elif source:
            countries.append(str(source))

    combined = " ".join(countries).lower()
    if "united states" in combined or "usa" in combined or re.search(r"\bus\b", combined):
        return True
    if combined.strip():
        return False

    location_text = (posting.get("locationsText") or "").lower()
    if "united states" in location_text or ", us" in location_text:
        return True
    return True  # unknown: leave it to downstream filtering


def _job_location(posting: dict, info: dict) -> str:
    locations_text = (posting.get("locationsText") or "").strip()
    if locations_text and not GENERIC_LOCATION_RE.match(locations_text):
        return locations_text
    return (info.get("location") or locations_text or "").strip()


def _job_url(host: str, site: str, external_path: str, info: dict) -> str:
    external_url = info.get("externalUrl")
    if external_url:
        return str(external_url)
    path = external_path if external_path.startswith("/") else f"/{external_path}"
    return f"https://{host}/{site}{path}"


def _build_job(company: str, host: str, tenant: str, site: str, posting: dict, info: dict) -> dict:
    external_path = posting.get("externalPath") or ""
    title = info.get("title") or posting.get("title") or ""
    job_id = (
        str(info.get("jobReqId") or "").strip()
        or str(info.get("jobPostingId") or "").strip()
        or external_path.rstrip("/").split("/")[-1]
    )
    description = strip_html(info.get("jobDescription") or "")
    return {
        "job_key": f"wd:{tenant}:{site}:{job_id}",
        "company": company,
        "title": title,
        "location": _job_location(posting, info),
        "url": _job_url(host, site, external_path, info),
        "posted_at": info.get("startDate"),
        "description": description,
    }


def fetch_workday(company: str, slug: str, hours: int = 24) -> list[dict]:
    host, tenant, site = parse_workday_url(slug)
    cxs_base = f"https://{host}/wday/cxs/{tenant}/{site}"
    max_days = max(1, math.ceil(hours / 24))
    cutoff_date = datetime.now().astimezone().date() - timedelta(days=max_days)

    with httpx.Client(headers=HEADERS, timeout=20) as client:
        def post_jobs(applied_facets: dict, offset: int) -> httpx.Response:
            return client.post(
                f"{cxs_base}/jobs",
                json={
                    "appliedFacets": applied_facets,
                    "limit": LIST_LIMIT,
                    "offset": offset,
                    "searchText": "",
                },
            )

        first_resp = post_jobs({}, 0)
        if first_resp.status_code != 200:
            return []
        first_data = first_resp.json()

        us_facet = _find_facet_value(
            first_data.get("facets"),
            lambda descriptor: bool(US_DESCRIPTOR_RE.fullmatch(descriptor.strip())),
        )
        applied_facets = {}
        postings: list[dict] = []

        if us_facet:
            facet_param, facet_id, _ = us_facet
            applied_facets = {facet_param: [facet_id]}
            us_resp = post_jobs(applied_facets, 0)
            if us_resp.status_code == 200:
                page_postings = us_resp.json().get("jobPostings") or []
                postings.extend(page_postings)
            else:
                return []
        else:
            postings.extend(first_data.get("jobPostings") or [])

        for page in range(1, MAX_PAGES):
            time.sleep(REQUEST_SLEEP)
            resp = post_jobs(applied_facets, page * LIST_LIMIT)
            if resp.status_code != 200:
                break
            page_postings = resp.json().get("jobPostings") or []
            if not page_postings:
                break
            postings.extend(page_postings)
            if len(page_postings) < LIST_LIMIT:
                break

        candidates = []
        for posting in postings:
            days_ago = _posted_days_ago(posting.get("postedOn"))
            if days_ago is None or days_ago > max_days:
                continue
            title = posting.get("title") or ""
            if not is_swe_title(title):
                continue
            candidates.append(posting)

        jobs = []
        for posting in candidates:
            external_path = posting.get("externalPath") or ""
            if not external_path:
                continue
            time.sleep(REQUEST_SLEEP)
            path = external_path if external_path.startswith("/") else f"/{external_path}"
            detail_resp = client.get(f"{cxs_base}{path}")
            if detail_resp.status_code != 200:
                continue
            detail_data = detail_resp.json() or {}
            info = detail_data.get("jobPostingInfo") or {}

            start_date = _parse_start_date(info.get("startDate"))
            if start_date is not None and start_date < cutoff_date:
                continue
            if not us_facet and not _is_us_detail(info, posting):
                continue

            jobs.append(_build_job(company, host, tenant, site, posting, info))

    return jobs
