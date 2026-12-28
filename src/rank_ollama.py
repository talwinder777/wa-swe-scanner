import ollama
import json

MODEL = "qwen3:14b"

def score_job(title: str, location: str, description: str) -> dict:
    prompt = f"""
You evaluate software engineering jobs for a mid-to-senior individual contributor (SDE 2 / SDE 3 / Senior) based in the United States.

Include roles whose primary work is building, maintaining, or operating software:
- SWE / SDE / backend / frontend / full-stack / mobile / distributed systems / cloud / infrastructure / platform / networking / systems / security engineering / DevOps / SRE / developer tooling.
- AI, ML, or agent engineering roles when software engineering (writing code, system design, production software) is a core requirement.
- Mid-to-senior IC roles (SDE 2 / SDE 3 / Senior) are in scope.

Exclude:
- Intern, internship, new grad, university roles.
- Staff and Principal roles (including Senior Staff, Staff Engineer, Principal Engineer).
- Managers, directors, VPs, heads of, or other people-management roles.
- Sales and pre-sales roles (including Sales Engineer, Account Executive, Account Manager, Specialist Seller), recruiting, legal, finance, marketing, operations, and QA-only roles.
- Pure research, data science, or analytics roles with no software engineering requirement.

Location:
- Must be based in the United States or open to US-based remote candidates (e.g. "Remote - United States", "United States", or a US city/state).
- Exclude roles restricted to Canada, EMEA, APAC, India, LATAM, or other non-US locations.

Compensation:
- Target $150K+ USD total comp. Use the posted US salary range if available; if compensation is not stated, do not reject solely for that reason — estimate from company and level.

Judge from the job description and responsibilities, not the title alone.

Score 0-100 for fit. Set match=true if and only if the role meets the criteria above and score >= 75. For excluded or non-matching roles, match=false and score should be low.

Title: {title}
Location: {location}
Description: {description[:12000]}

Return STRICT JSON only:
{{"match": true/false, "score": 0-100, "reason": "one short sentence"}}
"""
    resp = ollama.chat(
        model=MODEL,
        messages=[{"role": "user", "content": prompt}],
        format="json",
        options={"temperature": 0.1},
    )
    return json.loads(resp["message"]["content"])
