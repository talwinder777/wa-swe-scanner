import html
import re
import time
from datetime import datetime, timedelta, timezone

import httpx

from fetchers.workday import fetch_workday as _fetch_workday

APPLE_BASE = "https://jobs.apple.com"
APPLE_SEARCH_URL = f"{APPLE_BASE}/api/v1/search"
APPLE_DETAILS_URL = f"{APPLE_BASE}/api/v1/jobDetails"
APPLE_CSRF_URL = f"{APPLE_BASE}/api/v1/CSRFToken"
APPLE_MAX_PAGES = 10
# Apple Retail (APPST) reposts evergreen store roles with today's timestamp
APPLE_RETAIL_TEAM_CODES = {"APPST"}


def strip_html(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(text))).strip()


def is_fresh(dt_str: str | None, hours: int = 24) -> bool:
    if not dt_str:
        return True  # Fall back to SQLite first_seen_at
    try:
        dt = datetime.fromisoformat(dt_str.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - dt) <= timedelta(hours=hours)
    except Exception:
        return True


def fetch_greenhouse(company: str, slug: str, hours: int = 24) -> list[dict]:
    url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
    r = httpx.get(url, timeout=20)
    if r.status_code != 200:
        return []
    jobs = []
    for j in r.json().get("jobs", []):
        if is_fresh(j.get("updated_at"), hours=hours):
            jobs.append({
                "job_key": f"gh:{slug}:{j['id']}",
                "company": company,
                "title": j["title"],
                "location": j.get("location", {}).get("name", ""),
                "url": j["absolute_url"],
                "posted_at": j.get("updated_at"),
                "description": strip_html(j.get("content", "")),
            })
    return jobs


def _apple_posted_at(item: dict) -> datetime | None:
    raw = item.get("postDateInGMT")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def _apple_full_description(item: dict, detail: dict) -> str:
    parts = []
    summary = detail.get("jobSummary") or item.get("jobSummary")
    if summary:
        parts.append(strip_html(summary))
    for heading, key in (
        ("Description", "description"),
        ("Responsibilities", "responsibilities"),
        ("Minimum Qualifications", "minimumQualifications"),
        ("Preferred Qualifications", "preferredQualifications"),
    ):
        value = detail.get(key)
        if value:
            parts.append(f"{heading}\n{strip_html(value)}")
    return "\n\n".join(parts)


def fetch_apple(company: str, slug: str, hours: int = 24) -> list[dict]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "Origin": APPLE_BASE,
        "Referer": f"{APPLE_BASE}/en-us/search",
        "browser-locale": "en-US",
    }

    raw_jobs: dict[str, dict] = {}
    with httpx.Client(headers=headers, timeout=20) as client:
        csrf_resp = client.get(APPLE_CSRF_URL)
        if csrf_resp.status_code != 200:
            return []
        csrf_token = (
            csrf_resp.headers.get("x-apple-csrf-token")
            or csrf_resp.headers.get("X-Apple-CSRF-Token")
        )
        if csrf_token:
            client.headers["X-Apple-CSRF-Token"] = csrf_token

        for page in range(1, APPLE_MAX_PAGES + 1):
            payload = {
                "query": "",
                "filters": {"locations": ["postLocation-USA"]},
                "page": page,
                "locale": "en-us",
                "sort": "newest",
                "format": {
                    "longDate": "MMMM D, YYYY",
                    "mediumDate": "MMM D, YYYY",
                },
            }
            resp = client.post(APPLE_SEARCH_URL, json=payload)
            if resp.status_code in (401, 403, 429):
                raise RuntimeError(
                    f"Apple search blocked/throttled on page {page}: HTTP {resp.status_code}"
                )
            if resp.status_code != 200:
                break

            data = resp.json()
            root = data.get("res") if isinstance(data.get("res"), dict) else data
            batch = root.get("searchResults") or []
            if not batch:
                break

            hit_cutoff = False
            for item in batch:
                posted_at = _apple_posted_at(item)
                if posted_at is not None and posted_at < cutoff:
                    hit_cutoff = True
                    break  # sorted newest: everything after this is older too
                team = item.get("team") or {}
                if team.get("teamCode") in APPLE_RETAIL_TEAM_CODES:
                    continue
                position_id = str(item.get("positionId") or item.get("id") or "").strip()
                if not position_id:
                    continue
                if position_id not in raw_jobs:
                    raw_jobs[position_id] = item
                else:
                    existing_locs = raw_jobs[position_id].setdefault("locations", [])
                    existing_names = {
                        (loc.get("name") or "").strip() for loc in existing_locs
                    }
                    for loc in item.get("locations") or []:
                        name = (loc.get("name") or "").strip()
                        if name and name not in existing_names:
                            existing_locs.append(loc)
                            existing_names.add(name)

            total = root.get("totalRecords")
            if hit_cutoff:
                break
            if total is not None and page * 20 >= total:
                break
            time.sleep(0.8)  # keep pacing polite

        jobs = []
        for position_id, item in raw_jobs.items():
            detail: dict = {}
            detail_resp = client.get(f"{APPLE_DETAILS_URL}/{position_id}")
            if detail_resp.status_code in (401, 403, 429):
                raise RuntimeError(
                    f"Apple job details blocked/throttled for {position_id}: "
                    f"HTTP {detail_resp.status_code}"
                )
            if detail_resp.status_code == 200:
                detail_data = detail_resp.json()
                detail = (
                    detail_data.get("res")
                    if isinstance(detail_data.get("res"), dict)
                    else detail_data
                )

            location_names = []
            for loc in item.get("locations") or []:
                name = (loc.get("name") or "").strip()
                if name and name not in location_names:
                    location_names.append(name)

            slug_part = item.get("transformedPostingTitle") or ""
            jobs.append({
                "job_key": f"apple:{position_id}",
                "company": company,
                "title": item.get("postingTitle") or item.get("transformedPostingTitle") or "",
                "location": ", ".join(location_names),
                "url": f"{APPLE_BASE}/en-us/details/{position_id}/{slug_part}",
                "posted_at": item.get("postDateInGMT"),
                "description": _apple_full_description(item, detail),
            })
            time.sleep(0.3)  # keep pacing polite

    return jobs


def fetch_workday(company: str, slug: str, hours: int = 24) -> list[dict]:
    started = time.perf_counter()
    try:
        jobs = _fetch_workday(company, slug, hours=hours)
    except Exception as exc:
        elapsed = time.perf_counter() - started
        print(f"[WARN] Workday {company}: failed after {elapsed:.2f}s ({exc})")
        raise
    elapsed = time.perf_counter() - started
    print(f"[INFO] Workday {company}: fetched {len(jobs)} jobs in {elapsed:.2f}s")
    return jobs


def fetch_ashby(company: str, slug: str, hours: int = 24) -> list[dict]:
    url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
    r = httpx.get(url, timeout=20)
    if r.status_code != 200:
        return []
    jobs = []
    for j in r.json().get("jobs", []):
        if is_fresh(j.get("publishedAt"), hours=hours):
            desc = j.get("descriptionPlain") or strip_html(j.get("descriptionHtml", ""))
            jobs.append({
                "job_key": f"ashby:{slug}:{j['id']}",
                "company": company,
                "title": j["title"],
                "location": j.get("location", ""),
                "url": j.get("jobUrl", ""),
                "posted_at": j.get("publishedAt"),
                "description": desc,
            })
    return jobs
