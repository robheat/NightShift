"""Command line: python -m nightshift <status|run|add|list>"""

import argparse
import json
import os
import sys
from datetime import datetime, timezone

from . import budget
from .envfile import load_env_file
from .jobqueue import JobQueue
from .prompts import JOB_TYPES
from .runner import Runner, read_allowance, read_reset
from .venice import DEFAULT_BASE_URL, VeniceClient, VeniceError

HOME = os.environ.get("NIGHT_SHIFT_HOME") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_config(home=HOME):
    with open(os.path.join(home, "config.json"), encoding="utf-8") as fh:
        return json.load(fh)


def make_client(config, environ=None, transport=None):
    environ = os.environ if environ is None else environ
    key = environ.get("VENICE_API_KEY", "").strip()
    if not key:
        raise SystemExit(
            "VENICE_API_KEY isn't set. Put it in a file named .env next to config.json "
            "(see .env.example) or set it as an environment variable."
        )
    return VeniceClient(key, config.get("base_url", DEFAULT_BASE_URL), transport=transport)


def cmd_status(args, config, client, out):
    now = datetime.now(timezone.utc)
    a = read_allowance(client)
    reset = read_reset(client, now)
    m_diem, m_pct = float(config.get("margin_diem", 0.25)), float(config.get("margin_pct", 0.05))
    reason = budget.unsafe_reason(a)
    out(f"DIEM left this epoch: {a.diem_left if a.diem_left is not None else 'none (not staking)'}")
    out(f"Daily DIEM allocation: {a.allocation}")
    out(f"Requests are paid in: {a.currency}")
    out(f"Night Shift could spend now: {budget.spendable(a, m_diem, m_pct):.4f} DIEM "
        f"(keeps {budget.margin(a, m_diem, m_pct):.4f} spare)")
    out(f"Next reset: {reset.strftime('%Y-%m-%d %H:%M UTC')} "
        f"({(reset - now).total_seconds() / 3600:.1f} hours away)")
    out(f"Model: {config['model']}")
    if reason:
        out(f"Night Shift would NOT run: {reason}.")
    pending, _ = JobQueue(os.path.join(args.home, "jobs")).list_pending()
    out(f"Jobs waiting: {len(pending)}")
    return 0


def cmd_run(args, config, client, out):
    runner = Runner(config, client, JobQueue(os.path.join(args.home, "jobs")),
                    os.path.join(args.home, "drafts"), os.path.join(args.home, "logs"), log=out)
    summary = runner.run(ignore_window=args.now, dry_run=args.dry_run)
    return 0 if summary.get("failed", 0) == 0 else 1


def cmd_add(args, config, out):
    if args.type not in JOB_TYPES:
        out(f"Unknown type {args.type!r}. Use one of: {', '.join(JOB_TYPES)}")
        return 2
    name = JobQueue(os.path.join(args.home, "jobs")).add(
        args.type, args.site, args.topic, args.priority, args.notes or "")
    out(f"Queued {name}")
    return 0


def cmd_list(args, config, out):
    jobs, problems = JobQueue(os.path.join(args.home, "jobs")).list_pending()
    for j in jobs:
        out(f"[{j.get('priority', 5)}] {j['type']:<12} {j['site']:<14} {j['topic']}  ({j['_file']})")
    for name, err in problems:
        out(f"(bad file) {name}: {err}")
    if not jobs:
        out("No jobs waiting.")
    return 0


def build_parser():
    p = argparse.ArgumentParser(prog="nightshift", description="Spend leftover Venice DIEM on content drafts.")
    p.add_argument("--home", default=HOME, help=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="show DIEM left, reset time and queue size (spends nothing)")
    r = sub.add_parser("run", help="run queued jobs if it's close to the daily reset")
    r.add_argument("--now", action="store_true", help="ignore the time window (still spends only leftover DIEM)")
    r.add_argument("--dry-run", action="store_true", help="show what would run; spends nothing")
    a = sub.add_parser("add", help="queue a job")
    a.add_argument("--type", required=True, help="one of: " + ", ".join(JOB_TYPES))
    a.add_argument("--site", required=True, help="e.g. goto.cruises or jupiter.com")
    a.add_argument("--topic", required=True)
    a.add_argument("--priority", type=int, default=5, help="lower runs first (default 5)")
    a.add_argument("--notes", default="")
    sub.add_parser("list", help="show queued jobs")
    return p


def main(argv=None, environ=None, transport=None, out=print):
    args = build_parser().parse_args(argv)
    environ = os.environ if environ is None else environ
    load_env_file(os.path.join(args.home, ".env"), environ)
    config = load_config(args.home)
    if args.cmd == "add":
        return cmd_add(args, config, out)
    if args.cmd == "list":
        return cmd_list(args, config, out)
    client = make_client(config, environ, transport)
    try:
        if args.cmd == "status":
            return cmd_status(args, config, client, out)
        return cmd_run(args, config, client, out)
    except VeniceError as err:
        out(str(err))
        return 1
    except RuntimeError as err:
        out(str(err))
        return 1


if __name__ == "__main__":
    sys.exit(main())
