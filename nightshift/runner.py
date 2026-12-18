"""The nightly run: read the allowance, then spend only what is safely left."""

import csv
import os
from datetime import datetime, timezone

from . import budget
from .jobqueue import slugify
from .prompts import build_messages, job_max_tokens
from .venice import VeniceError


class RunLock:
    def __init__(self, path):
        self.path = path
        self.fd = None

    def __enter__(self):
        try:
            self.fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            raise RuntimeError(
                f"another Night Shift run seems to be going (lock file {self.path}). "
                "If none is, delete that file."
            )
        os.write(self.fd, str(os.getpid()).encode())
        return self

    def __exit__(self, *exc):
        os.close(self.fd)
        try:
            os.remove(self.path)
        except FileNotFoundError:
            pass


def find_model(models_payload, model_id):
    for entry in (models_payload or {}).get("data", []):
        if entry.get("id") == model_id:
            return entry
    return None


def read_allowance(client):
    return budget.Allowance.from_balance(client.balance())


def read_reset(client, now):
    try:
        data = (client.rate_limits() or {}).get("data") or {}
        return budget.next_reset(now, data.get("nextEpochBegins"))
    except VeniceError:
        return budget.next_midnight_utc(now)


def write_draft(drafts_dir, job, content, meta, now):
    site_dir = os.path.join(drafts_dir, slugify(job["site"]))
    os.makedirs(site_dir, exist_ok=True)
    base = f"{now.strftime('%Y-%m-%d')}-{slugify(job['type'], 20)}-{slugify(job['topic'], 50)}"
    path, n = os.path.join(site_dir, base + ".md"), 1
    while os.path.exists(path):
        n += 1
        path = os.path.join(site_dir, f"{base}-{n}.md")
    header = ["---", "status: DRAFT (not reviewed, not published)"]
    header += [f"{k}: {v}" for k, v in meta.items()]
    header += ["---", ""]
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(header) + content.strip() + "\n")
    return path


def append_ledger(path, row):
    new = not os.path.exists(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(row))
        if new:
            w.writeheader()
        w.writerow(row)


class Runner:
    def __init__(self, config, client, queue, drafts_dir, logs_dir, clock=None, log=print):
        self.config = config
        self.client = client
        self.queue = queue
        self.drafts_dir = drafts_dir
        self.logs_dir = logs_dir
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.log = log

    def _margin_args(self):
        return float(self.config.get("margin_diem", 0.25)), float(self.config.get("margin_pct", 0.05))

    def run(self, ignore_window=False, dry_run=False):
        os.makedirs(self.logs_dir, exist_ok=True)
        with RunLock(os.path.join(self.logs_dir, "night-shift.lock")):
            return self._run(ignore_window, dry_run)

    def _run(self, ignore_window, dry_run):
        summary = {"ran": 0, "skipped": 0, "failed": 0, "spent_estimate": 0.0, "stopped": None}
        cfg = self.config
        now = self.clock()

        allowance = read_allowance(self.client)
        reason = budget.unsafe_reason(allowance)
        if reason:
            summary["stopped"] = reason
            self.log(f"Not running: {reason}.")
            return summary

        reset = read_reset(self.client, now)
        window = float(cfg.get("window_minutes", 120))
        stop_before = float(cfg.get("stop_minutes_before_reset", 5))
        minutes_left = (reset - now).total_seconds() / 60
        if not ignore_window and minutes_left > window:
            summary["stopped"] = f"outside the run window ({minutes_left:.0f} min to reset, window {window:.0f})"
            self.log(f"Not running yet: reset is {minutes_left:.0f} minutes away; runs in the last {window:.0f}.")
            return summary

        model_id = cfg["model"]
        entry = find_model(self.client.models(), model_id)
        if entry is None:
            summary["stopped"] = f"model {model_id} not found on Venice"
            self.log(f"Not running: model {model_id!r} isn't in Venice's model list. Pick another in config.json.")
            return summary
        prices = budget.model_prices(entry)

        jobs, problems = self.queue.list_pending()
        for name, err in problems:
            self.log(f"Ignoring job file {name}: {err}")
        if not jobs:
            summary["stopped"] = "queue empty"
            self.log("Queue is empty. Add jobs with: python -m nightshift add ...")
            return summary

        margin_diem, margin_pct = self._margin_args()
        run_cap = cfg.get("max_diem_per_run")
        max_jobs = int(cfg.get("max_jobs_per_run", 25))
        spent = 0.0
        first = True
        self.log(f"DIEM left {allowance.diem_left:.4f} of {allowance.allocation:.2f}; "
                 f"spendable {budget.spendable(allowance, margin_diem, margin_pct):.4f}; "
                 f"model {model_id}; reset in {minutes_left:.0f} min.")

        for job in jobs:
            if summary["ran"] >= max_jobs:
                summary["stopped"] = f"reached max_jobs_per_run ({max_jobs})"
                break
            now = self.clock()
            if not ignore_window and (reset - now).total_seconds() / 60 < stop_before:
                summary["stopped"] = "too close to reset"
                break
            if not first and not dry_run:
                # Re-read before every job: other apps on the same account may be spending too.
                allowance = read_allowance(self.client)
                reason = budget.unsafe_reason(allowance)
                if reason:
                    summary["stopped"] = reason
                    break
            first = False

            try:
                messages = build_messages(job, cfg)
            except ValueError as err:
                self.queue.mark_failed(job, error=str(err))
                summary["failed"] += 1
                continue
            max_out = job_max_tokens(job, cfg)
            prompt_tokens = budget.estimate_tokens("".join(m["content"] for m in messages))
            worst = budget.worst_case_cost(prompt_tokens, max_out, prices)
            available = budget.spendable(allowance, margin_diem, margin_pct)
            if dry_run:
                available -= spent
            if run_cap is not None:
                available = min(available, float(run_cap) - spent)
            if worst > available:
                self.log(f"Skip {job['_file']}: worst case {worst:.4f} DIEM, only {max(available, 0):.4f} safely left.")
                summary["skipped"] += 1
                continue

            if dry_run:
                self.log(f"Would run {job['_file']} ({job['type']}, {job['site']}): up to {worst:.4f} DIEM.")
                spent += worst
                summary["ran"] += 1
                continue

            try:
                resp = self.client.chat(model_id, messages, max_out, float(cfg.get("temperature", 0.6)))
            except VeniceError as err:
                if err.insufficient_balance:
                    summary["stopped"] = "Venice reported insufficient balance"
                    self.log("Stopping: Venice says the balance ran out. The job stays queued.")
                    break
                if err.transient:
                    summary["stopped"] = f"Venice busy or unreachable ({err.status})"
                    self.log(f"Stopping: {err}. The job stays queued for tomorrow.")
                    break
                self.queue.mark_failed(job, error=str(err))
                summary["failed"] += 1
                self.log(f"Failed {job['_file']}: {err}")
                continue

            choice = ((resp.get("choices") or [{}])[0].get("message") or {})
            content = choice.get("content") or ""
            usage = resp.get("usage") or {}
            cost = budget.actual_cost(usage, prices)
            spent += cost
            if not content.strip():
                self.queue.mark_failed(job, error="empty response", cost_diem=round(cost, 6))
                summary["failed"] += 1
                continue
            stamp = self.clock()
            meta = {
                "site": job["site"], "type": job["type"], "topic": job["topic"],
                "model": model_id, "generated_utc": stamp.strftime("%Y-%m-%d %H:%M"),
                "prompt_tokens": usage.get("prompt_tokens", ""),
                "completion_tokens": usage.get("completion_tokens", ""),
                "cost_diem": f"{cost:.6f}",
                "finish_reason": (resp.get("choices") or [{}])[0].get("finish_reason", ""),
            }
            path = write_draft(self.drafts_dir, job, content, meta, stamp)
            self.queue.mark_done(job, draft=os.path.relpath(path, os.path.dirname(self.drafts_dir)),
                                 cost_diem=round(cost, 6), model=model_id,
                                 finished=stamp.strftime("%Y-%m-%dT%H:%M:%SZ"))
            append_ledger(os.path.join(self.logs_dir, "ledger.csv"), {
                "utc": stamp.strftime("%Y-%m-%d %H:%M:%S"), "job": job["_file"], "site": job["site"],
                "type": job["type"], "model": model_id, "prompt_tokens": usage.get("prompt_tokens", 0),
                "completion_tokens": usage.get("completion_tokens", 0), "cost_diem": f"{cost:.6f}",
                "draft": os.path.basename(path),
            })
            summary["ran"] += 1
            self.log(f"Drafted {os.path.basename(path)} for {cost:.4f} DIEM.")

        summary["spent_estimate"] = round(spent, 6)
        verb = "would spend up to" if dry_run else "spent about"
        self.log(f"Done: {summary['ran']} job(s), {summary['skipped']} skipped, "
                 f"{summary['failed']} failed; {verb} {spent:.4f} DIEM.")
        return summary
