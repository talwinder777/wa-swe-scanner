import html
import re
from datetime import datetime, timedelta, timezone

import httpx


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
