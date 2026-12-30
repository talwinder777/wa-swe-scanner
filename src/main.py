import csv
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from db import init_db, is_new_job, save_job
from fetchers.ats import fetch_apple, fetch_ashby, fetch_greenhouse, fetch_workday
from rank_ollama import score_job

SOURCES_CSV = Path("data/company_sources_final-v3.csv")
OUTPUT_DIR = Path("outputs")

# Deterministic title filters (runs before Ollama to save GPU cycles)
INCLUDE_TITLE = re.compile(
    r"\b(software engineer|sde|swe|backend|distributed systems|infrastructure|infra|systems engineer|platform engineer|cloud engineer|networking)\b",
    re.IGNORECASE,
)
EXCLUDE_TITLE = re.compile(
    r"\b("
    r"intern|internship|new grad|university|"
    r"sales|account executive|account manager|client partner|client account|"
    r"specialist seller|seller|sdr|bdr|customer success|"
    r"recruiter|recruiting|talent acquisition|talent partner|"
    r"legal|counsel|finance|accountant|accounting|"
    r"marketing|strategist|strategic projects|scrum master|"
    r"strategy & operations|operations associate|operations specialist|"
    r"business operations|sales operations|people operations|revenue operations|"
    r"data scientist|data analyst|business analyst|"
    r"qa|test engineer"
    r")\b",
    re.IGNORECASE,
)
# Exclude management titles unless the title clearly names an IC engineering role
# (e.g. keep "Frontend Engineer, Ads Campaign Manager", drop "Engineering Manager").
MANAGEMENT_TITLE = re.compile(
    r"\b(managers?|directors?|vps?|vice president|head of|chief)\b",
    re.IGNORECASE,
)
IC_ENGINEERING_TITLE = re.compile(
    r"\b(engineer|developer|swe|sde|architect)\b",
    re.IGNORECASE,
)
LOCATION_MATCH = re.compile(
    r"\b(seattle|bellevue|redmond|washington|wa|remote|united states|us)\b",
    re.IGNORECASE,
)


def passes_filters(job: dict) -> bool:
    title = job.get("title", "")
    location = job.get("location", "")
    if EXCLUDE_TITLE.search(title):
        return False
    if MANAGEMENT_TITLE.search(title) and not IC_ENGINEERING_TITLE.search(title):
        return False
    # if not INCLUDE_TITLE.search(title):
    #     return False
    # if location and not LOCATION_MATCH.search(location):
    #     return False
    return True


def fetch_company(row: dict) -> list[dict]:
    company = row["company"].strip()
    ats_type = row["ats_type"].strip().lower()
    slug = row["slug_or_url"].strip()

    if ats_type == "greenhouse":
        return fetch_greenhouse(company, slug)
    elif ats_type == "ashby":
        return fetch_ashby(company, slug)
    elif ats_type == "apple":
        return fetch_apple(company, slug)
    elif ats_type == "workday":
        return fetch_workday(company, slug)
    return []


def run(baseline: bool = False):
    init_db()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    new_matches = []
    total_fetched = 0

    with SOURCES_CSV.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if row.get("enabled", "").strip().lower() != "true":
                continue

            company = row["company"].strip()
            print(f"[INFO] Scanning {company} ({row['ats_type']})...")
            try:
                jobs = fetch_company(row)
            except Exception as e:
                print(f"[WARN] Failed {company}: {e}")
                continue

            total_fetched += len(jobs)
            for job in jobs:
                if not is_new_job(job["job_key"]):
                    print(f"  [INFO] Skipping already seen job: {job['title']} ({job['location']})")
                    continue

                if baseline:
                    # Day 1 baseline: record everything as seen without flooding Ollama
                    save_job(job)
                    continue

                if not passes_filters(job):
                    print(f"  [INFO] Excluding job due to EXCLUDE_TITLE regex: {job['title']} ({job['location']})")
                    job["fit_reason"] = "Excluded by EXCLUDE_TITLE regex"
                    save_job(job)
                    continue

                print(f"  -> Scoring: {job['title']} ({job['location']})")
                try:
                    verdict = score_job(
                        title=job["title"],
                        location=job.get("location", ""),
                        description=job.get("description", job["title"]),
                    )
                    job["ollama_score"] = verdict.get("score")
                    job["fit_reason"] = verdict.get("reason")
                    if verdict.get("match"):
                        new_matches.append(job)
                except Exception as e:
                    print(f"  [WARN] Ollama error for {job['title']}: {e}")

                save_job(job)

    if baseline:
        print(f"\n[DONE] Baseline pass complete. Recorded {total_fetched} open jobs into data/jobs.db.")
        return

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    report_path = OUTPUT_DIR / f"{today}.md"
    lines = [f"# Fresh SWE Jobs — {today}\n"]
    if not new_matches:
        lines.append("No new matching roles found in the last 24 hours.\n")
    else:
        for j in sorted(new_matches, key=lambda x: x.get("ollama_score") or 0, reverse=True):
            lines.append(
                f"- **[{j['company']} — {j['title']}]({j['url']})** "
                f"| Score: `{j.get('ollama_score')}` | {j.get('location')}\n"
                f"  - {j.get('fit_reason')}\n"
            )

    report_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n[DONE] Scanned {total_fetched} fresh postings. {len(new_matches)} matched -> {report_path}")


if __name__ == "__main__":
    is_baseline = "--baseline" in sys.argv
    run(baseline=is_baseline)
