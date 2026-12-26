import ollama
import json

MODEL = "qwen3:14b"

def score_job(title: str, location: str, description: str) -> dict:
    prompt = f"""
You evaluate software engineering jobs for a mid-to-senior engineer (SDE 2 / SDE 3 / Senior) in Seattle, WA.
Criteria:
- Must be SWE / SDE / Backend / Distributed Systems / Cloud / Infra / Networking / Systems.
- Target comp: $150K+ total comp.
- Exclude: Intern, New Grad, Manager, Director, Sales, QA-only.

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
