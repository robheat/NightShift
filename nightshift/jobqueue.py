"""Job queue as plain JSON files, easy to read and edit by hand.

jobs/pending/*.json  waiting (lowest priority number runs first)
jobs/done/*.json     finished, with the draft path and cost added
jobs/failed/*.json   rejected by Venice, with the error added
"""

import json
import os
import re
from datetime import datetime, timezone

REQUIRED = ("type", "site", "topic")


def slugify(text, limit=60):
    slug = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")
    return (slug[:limit].rstrip("-")) or "job"


class JobQueue:
    def __init__(self, root):
        self.root = root
        self.pending = os.path.join(root, "pending")
        self.done = os.path.join(root, "done")
        self.failed = os.path.join(root, "failed")
        for d in (self.pending, self.done, self.failed):
            os.makedirs(d, exist_ok=True)

    def list_pending(self):
        jobs, problems = [], []
        for name in sorted(os.listdir(self.pending)):
            if not name.endswith(".json"):
                continue
            path = os.path.join(self.pending, name)
            try:
                with open(path, encoding="utf-8") as fh:
                    job = json.load(fh)
                missing = [k for k in REQUIRED if not job.get(k)]
                if missing:
                    raise ValueError("missing " + ", ".join(missing))
            except (ValueError, OSError) as err:
                problems.append((name, str(err)))
                continue
            job["_file"] = name
            jobs.append(job)
        jobs.sort(key=lambda j: (int(j.get("priority", 5)), str(j.get("created", "")), j["_file"]))
        return jobs, problems

    def add(self, job_type, site, topic, priority=5, notes="", now=None):
        now = now or datetime.now(timezone.utc)
        job = {
            "type": job_type,
            "site": site,
            "topic": topic,
            "priority": int(priority),
            "notes": notes,
            "created": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        base = f"{now.strftime('%Y%m%d-%H%M%S')}-{slugify(topic, 40)}"
        name, n = base + ".json", 1
        while os.path.exists(os.path.join(self.pending, name)):
            n += 1
            name = f"{base}-{n}.json"
        with open(os.path.join(self.pending, name), "w", encoding="utf-8") as fh:
            json.dump(job, fh, indent=2)
        return name

    def _move(self, job, dest_dir, extra):
        name = job["_file"]
        data = {k: v for k, v in job.items() if k != "_file"}
        data.update(extra)
        with open(os.path.join(dest_dir, name), "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        os.remove(os.path.join(self.pending, name))

    def mark_done(self, job, **extra):
        self._move(job, self.done, extra)

    def mark_failed(self, job, **extra):
        self._move(job, self.failed, extra)
