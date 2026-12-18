"""Prompt templates for each kind of job."""

BASE_RULES = """Rules for every draft:
- Write for real readers first, search engines second. Plain, friendly, specific.
- Do not invent facts. Anything that changes or that you are not sure of (prices, opening hours,
  dates, distances, ship sizes, deck counts, terminal names, phone numbers, addresses) gets a
  [CHECK] marker right after it, so the editor can verify it before publishing.
- Never write fake reviews, quotes, testimonials or first-hand experiences.
- No links unless the topic gives them. Do not make up URLs.
- Output Markdown only. Start with these three lines, then the article:
  Title: <page title, under 60 characters>
  Meta description: <under 155 characters>
  Slug: <lowercase-words-with-hyphens>
"""

JOB_TYPES = {
    "port_page": {
        "max_completion_tokens": 3500,
        "task": (
            "Write a cruise port guide for: {topic}.\n"
            "Cover: where ships dock and how to get into town, top things to do near the port, "
            "a few half-day and full-day ideas, getting around, money and tipping, what to wear, "
            "and a short FAQ (4-6 questions). About 1,000-1,400 words."
        ),
    },
    "ship_page": {
        "max_completion_tokens": 3500,
        "task": (
            "Write a cruise ship guide for: {topic}.\n"
            "Cover: who the ship suits, cabins at a glance, dining, things to do on board, "
            "kids and families, pros and cons, and a short FAQ (4-6 questions). "
            "About 1,000-1,400 words. Put [CHECK] on every number."
        ),
    },
    "faq": {
        "max_completion_tokens": 2000,
        "task": (
            "Write a set of 8-10 frequently asked questions with clear answers about: {topic}.\n"
            "Each answer 40-90 words. Use '### ' for each question."
        ),
    },
    "local_event": {
        "max_completion_tokens": 1800,
        "task": (
            "Write an event write-up for: {topic}.\n"
            "Cover: what it is, who it suits, when and where, cost, parking and getting there, "
            "and tips. About 400-600 words. Put [CHECK] on every date, time, price and address."
        ),
    },
    "local_guide": {
        "max_completion_tokens": 3000,
        "task": (
            "Write a local guide page about: {topic}.\n"
            "Practical and specific, with a short FAQ at the end. About 900-1,200 words."
        ),
    },
    "custom": {
        "max_completion_tokens": 2500,
        "task": "{topic}",
    },
}


def job_max_tokens(job, config):
    overrides = config.get("max_completion_tokens", {})
    spec = JOB_TYPES.get(job["type"], JOB_TYPES["custom"])
    return int(job.get("max_completion_tokens")
               or overrides.get(job["type"])
               or spec["max_completion_tokens"])


def build_messages(job, config):
    if job["type"] not in JOB_TYPES:
        raise ValueError(f"unknown job type {job['type']!r}; use one of {', '.join(JOB_TYPES)}")
    site = job["site"]
    profile = (config.get("sites") or {}).get(site, {})
    about = profile.get("about", f"the website {site}")
    voice = profile.get("voice", "")
    system = (
        f"You are a careful content writer drafting pages for {site}: {about}.\n"
        + (f"House style: {voice}\n" if voice else "")
        + BASE_RULES
    )
    user = JOB_TYPES[job["type"]]["task"].format(topic=job["topic"])
    if job.get("notes"):
        user += "\n\nEditor's notes: " + str(job["notes"])
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]
