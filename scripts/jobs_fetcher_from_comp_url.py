import html
import re
import time
from datetime import datetime, timedelta, timezone

import requests

BASE = "https://jobs.apple.com"
SEARCH_URL = f"{BASE}/api/v1/search"
DETAILS_URL = f"{BASE}/api/v1/jobDetails"
CSRF_URL = f"{BASE}/api/v1/CSRFToken"

US_LOCATION_FILTER = {"locations": ["postLocation-USA"]}

# Apple Retail (APPST) reposts evergreen store roles with today's timestamp
APPLE_RETAIL_TEAM_CODES = {"APPST"}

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


def create_session() -> requests.Session:
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "Origin": BASE,
        "Referer": f"{BASE}/en-us/search",
        "browser-locale": "en-US",
    })

    # Handshake: session stores cookies; token comes back in response headers
    csrf_resp = session.get(CSRF_URL, timeout=15)
    csrf_resp.raise_for_status()
    csrf_token = (
        csrf_resp.headers.get("x-apple-csrf-token")
        or csrf_resp.headers.get("X-Apple-CSRF-Token")
    )
    if csrf_token:
        session.headers["X-Apple-CSRF-Token"] = csrf_token
    return session


def parse_posted_at(item: dict) -> datetime | None:
    raw = item.get("postDateInGMT")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def is_swe_related(title: str) -> bool:
    return bool(SWE_TITLE_INCLUDE.search(title)) and not bool(
        SWE_TITLE_EXCLUDE.search(title)
    )


def fetch_apple_jobs(
    query: str = "",
    max_pages: int = 10,
    filters: dict | None = None,
    posted_within_hours: float | None = None,
    us_only: bool = True,
    session: requests.Session | None = None,
) -> list[dict]:
    session = session or create_session()

    filters = dict(filters or {})
    if us_only:
        filters.setdefault("locations", US_LOCATION_FILTER["locations"])

    cutoff = None
    if posted_within_hours is not None:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=posted_within_hours)

    jobs: list[dict] = []
    for page in range(1, max_pages + 1):
        # Note: omitting `format` can silently return empty results on this endpoint
        payload = {
            "query": query,
            "filters": filters,
            "page": page,
            "locale": "en-us",
            "sort": "newest",
            "format": {
                "longDate": "MMMM D, YYYY",
                "mediumDate": "MMM D, YYYY",
            },
        }
        resp = session.post(SEARCH_URL, json=payload, timeout=20)
        if resp.status_code in (401, 403, 429):
            raise RuntimeError(f"Blocked/throttled on page {page}: HTTP {resp.status_code}")
        resp.raise_for_status()

        data = resp.json()
        # Current API wraps results in {"res": {...}}; fall back to top-level
        root = data.get("res") if isinstance(data.get("res"), dict) else data
        batch = (
            root.get("searchResults")
            or data.get("searchResults")
            or data.get("results")
            or data.get("jobs")
            or []
        )
        if not batch:
            break

        hit_cutoff = False
        if cutoff is not None:
            fresh_batch = []
            for item in batch:
                posted_at = parse_posted_at(item)
                if posted_at is not None and posted_at < cutoff:
                    hit_cutoff = True
                    break  # sorted newest: everything after this is older too
                fresh_batch.append(item)
            batch = fresh_batch

        jobs.extend(batch)
        total = root.get("totalRecords")
        if hit_cutoff:
            break
        if total is not None and page * 20 >= total:
            break
        time.sleep(0.8)  # keep pacing polite

    return jobs


def filter_swe_jobs(jobs: list[dict]) -> list[dict]:
    results = []
    for item in jobs:
        team = item.get("team") or {}
        if team.get("teamCode") in APPLE_RETAIL_TEAM_CODES:
            continue
        title = item.get("postingTitle") or item.get("transformedPostingTitle") or ""
        if is_swe_related(title):
            results.append(item)
    return results


def _strip_html(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", text)).strip()


def build_full_description(detail: dict) -> str:
    sections = [
        ("Description", detail.get("description")),
        ("Responsibilities", detail.get("responsibilities")),
        ("Minimum Qualifications", detail.get("minimumQualifications")),
        ("Preferred Qualifications", detail.get("preferredQualifications")),
    ]
    parts = []
    summary = detail.get("jobSummary")
    if summary:
        parts.append(_strip_html(summary))
    for heading, body in sections:
        if body:
            parts.append(f"{heading}\n{_strip_html(body)}")
    return "\n\n".join(parts)


def fetch_job_description(
    position_id: str,
    session: requests.Session | None = None,
) -> str:
    session = session or create_session()
    resp = session.get(f"{DETAILS_URL}/{position_id}", timeout=20)
    if resp.status_code in (401, 403, 429):
        raise RuntimeError(f"Blocked/throttled fetching job {position_id}: HTTP {resp.status_code}")
    resp.raise_for_status()

    data = resp.json()
    detail = data.get("res") if isinstance(data.get("res"), dict) else data
    return build_full_description(detail)


def enrich_with_descriptions(
    jobs: list[dict],
    session: requests.Session | None = None,
) -> list[dict]:
    session = session or create_session()
    for item in jobs:
        pos_id = item.get("positionId") or item.get("id")
        if not pos_id:
            continue
        item["description"] = fetch_job_description(str(pos_id), session=session)
        time.sleep(0.3)
    return jobs


def job_url(item: dict) -> str:
    pos_id = item.get("positionId") or ""
    slug = item.get("transformedPostingTitle") or ""
    return f"{BASE}/en-us/details/{pos_id}/{slug}"


if __name__ == "__main__":
    print("Fetching US Apple jobs posted in the last 24 hours...")
    session = create_session()
    recent = fetch_apple_jobs(
        query="",
        max_pages=10,
        posted_within_hours=24,
        us_only=True,
        session=session,
    )
    results = filter_swe_jobs(recent)
    enrich_with_descriptions(results, session=session)
    print(f"Fetched {len(recent)} recent US items; {len(results)} SWE-related")
    for item in results:
        title = item.get("postingTitle") or item.get("title")
        pos_id = item.get("positionId") or item.get("id")
        team = (item.get("team") or {}).get("teamName")
        locations = ", ".join(
            loc.get("name", "") for loc in item.get("locations") or [] if loc.get("name")
        )
        posted = item.get("postDateInGMT", "")
        description = item.get("description", "")
        print(
            f"- [{pos_id}] {title} | {team} | {locations} | {posted} | "
            f"{job_url(item)} | description: {len(description)} chars"
        )
