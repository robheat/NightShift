import io
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timezone

from nightshift import budget
from nightshift.cli import main
from nightshift.envfile import load_env_file
from nightshift.jobqueue import JobQueue
from nightshift.prompts import build_messages
from nightshift.runner import Runner, RunLock
from nightshift.venice import VeniceClient

from tests.fake_venice import FakeVenice

CONFIG = {
    "model": "test-model", "margin_diem": 0.25, "margin_pct": 0.05,
    "window_minutes": 120, "stop_minutes_before_reset": 5, "max_jobs_per_run": 25,
    "max_diem_per_run": None, "max_completion_tokens": {},
    "sites": {"goto.cruises": {"about": "a cruise site", "voice": "warm"}},
}
IN_WINDOW = datetime(2026, 12, 17, 23, 0, tzinfo=timezone.utc)     # 60 min before reset
OUT_WINDOW = datetime(2026, 12, 17, 15, 0, tzinfo=timezone.utc)    # 9 hours before reset


class Base(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.queue = JobQueue(os.path.join(self.home, "jobs"))
        self.lines = []

    def tearDown(self):
        shutil.rmtree(self.home)

    def runner(self, fake, config=None, now=IN_WINDOW):
        client = VeniceClient("test-key", transport=fake)
        return Runner(config or CONFIG, client, self.queue, os.path.join(self.home, "drafts"),
                      os.path.join(self.home, "logs"), clock=lambda: now, log=self.lines.append)

    def add_jobs(self, n, job_type="port_page"):
        for i in range(n):
            self.queue.add(job_type, "goto.cruises", f"Port {i}", priority=5,
                           now=datetime(2026, 12, 17, 12, 0, i, tzinfo=timezone.utc))


class BudgetTests(unittest.TestCase):
    def test_margin_uses_larger_of_fixed_and_percent(self):
        a = budget.Allowance(5.0, 10.0, "DIEM", True)
        self.assertAlmostEqual(budget.margin(a, 0.25, 0.05), 0.5)
        self.assertAlmostEqual(budget.spendable(a, 0.25, 0.05), 4.5)
        small = budget.Allowance(0.2, 1.0, "DIEM", True)
        self.assertEqual(budget.spendable(small, 0.25, 0.05), 0.0)

    def test_unsafe_when_not_paying_in_diem(self):
        self.assertIsNone(budget.unsafe_reason(budget.Allowance(1.0, 1.0, "DIEM", True)))
        self.assertIn("USD", budget.unsafe_reason(budget.Allowance(1.0, 1.0, "USD", True)))
        self.assertIsNotNone(budget.unsafe_reason(budget.Allowance(1.0, 1.0, None, True)))
        self.assertIsNotNone(budget.unsafe_reason(budget.Allowance(1.0, 1.0, "DIEM", False)))
        self.assertIsNotNone(budget.unsafe_reason(budget.Allowance(None, 0.0, "DIEM", True)))

    def test_worst_case_is_padded_and_above_actual(self):
        prices = (2.0, 10.0)
        worst = budget.worst_case_cost(1000, 3500, prices)
        self.assertAlmostEqual(worst, (1000 * 2 + 3500 * 10) / 1e6 * 1.25)
        self.assertLess(budget.actual_cost({"prompt_tokens": 1000, "completion_tokens": 3500}, prices), worst)

    def test_reset_time(self):
        now = datetime(2026, 12, 17, 22, 30, tzinfo=timezone.utc)
        self.assertEqual(budget.next_reset(now, None), datetime(2026, 12, 18, tzinfo=timezone.utc))
        self.assertEqual(budget.next_reset(now, "2026-12-18T00:00:00.000Z"),
                         datetime(2026, 12, 18, tzinfo=timezone.utc))
        # a stale value from the past falls back to midnight UTC
        self.assertEqual(budget.next_reset(now, "2026-12-17T00:00:00Z"),
                         datetime(2026, 12, 18, tzinfo=timezone.utc))

    def test_model_prices_fall_back_to_usd(self):
        entry = {"id": "m", "model_spec": {"pricing": {"input": {"usd": 1.0}, "output": {"usd": 4.0}}}}
        self.assertEqual(budget.model_prices(entry), (1.0, 4.0))
        with self.assertRaises(ValueError):
            budget.model_prices({"id": "m", "model_spec": {"pricing": {}}})


class RunnerTests(Base):
    def test_runs_jobs_and_writes_drafts(self):
        fake = FakeVenice(diem_left=2.0)
        self.add_jobs(3)
        summary = self.runner(fake).run()
        self.assertEqual(summary["ran"], 3)
        drafts = os.listdir(os.path.join(self.home, "drafts", "goto-cruises"))
        self.assertEqual(len(drafts), 3)
        with open(os.path.join(self.home, "drafts", "goto-cruises", sorted(drafts)[0]), encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("status: DRAFT (not reviewed, not published)", text)
        self.assertIn("model: test-model", text)
        self.assertEqual(len(os.listdir(self.queue.done)), 3)
        self.assertEqual(os.listdir(self.queue.pending), [])
        self.assertTrue(os.path.exists(os.path.join(self.home, "logs", "ledger.csv")))
        self.assertEqual(fake.usd_spent, 0.0)

    def test_chat_request_turns_off_web_search_and_system_prompt(self):
        fake = FakeVenice()
        self.add_jobs(1)
        self.runner(fake).run()
        body = [c[2] for c in fake.calls if c[1] == "/chat/completions"][0]
        self.assertEqual(body["venice_parameters"]["enable_web_search"], "off")
        self.assertFalse(body["venice_parameters"]["include_venice_system_prompt"])
        self.assertEqual(body["max_completion_tokens"], 3500)

    def test_outside_window_spends_nothing(self):
        fake = FakeVenice()
        self.add_jobs(2)
        summary = self.runner(fake, now=OUT_WINDOW).run()
        self.assertEqual(fake.chat_count(), 0)
        self.assertIn("outside the run window", summary["stopped"])

    def test_now_flag_ignores_window_but_not_budget(self):
        fake = FakeVenice(diem_left=0.3)  # margin 0.5 -> nothing spendable
        self.add_jobs(1)
        summary = self.runner(fake, now=OUT_WINDOW).run(ignore_window=True)
        self.assertEqual(fake.chat_count(), 0)
        self.assertEqual(summary["skipped"], 1)

    def test_refuses_when_paying_in_usd(self):
        fake = FakeVenice(currency="USD")
        self.add_jobs(2)
        summary = self.runner(fake).run()
        self.assertEqual(fake.chat_count(), 0)
        self.assertIn("not DIEM", summary["stopped"])

    def test_never_spills_into_usd_even_with_a_big_queue(self):
        # each call costs 0.016 DIEM in the fake; worst case per job ~0.048
        fake = FakeVenice(diem_left=0.8, allocation=1.0)
        self.add_jobs(40)
        summary = self.runner(fake, config=dict(CONFIG, max_jobs_per_run=100)).run()
        self.assertEqual(fake.usd_spent, 0.0)
        self.assertGreaterEqual(fake.diem_left, 0.25)  # margin kept
        self.assertGreater(summary["ran"], 0)
        self.assertGreater(summary["skipped"], 0)
        self.assertTrue(os.listdir(self.queue.pending))  # leftovers wait for tomorrow

    def test_rechecks_balance_when_other_apps_spend(self):
        fake = FakeVenice(diem_left=1.0, allocation=1.0, spend_elsewhere=0.2)
        self.add_jobs(10)
        self.runner(fake).run()
        self.assertEqual(fake.usd_spent, 0.0)
        self.assertGreaterEqual(fake.diem_left, 0.0)
        balance_reads = sum(1 for c in fake.calls if c[1] == "/billing/balance")
        self.assertGreater(balance_reads, fake.chat_count())

    def test_run_cap(self):
        fake = FakeVenice(diem_left=5.0)
        self.add_jobs(10)
        cfg = dict(CONFIG, max_diem_per_run=0.1)
        self.runner(fake, config=cfg).run()
        self.assertLessEqual(fake.chat_count() * 0.016, 0.1 + 1e-9)

    def test_insufficient_balance_stops_and_keeps_job(self):
        fake = FakeVenice(chat_error=(402, {"error": "INSUFFICIENT_BALANCE"}))
        self.add_jobs(3)
        summary = self.runner(fake).run()
        self.assertEqual(fake.chat_count(), 1)
        self.assertIn("insufficient", summary["stopped"])
        self.assertEqual(len(os.listdir(self.queue.pending)), 3)

    def test_transient_error_keeps_job(self):
        fake = FakeVenice(chat_error=(503, {"error": "at capacity"}))
        self.add_jobs(2)
        self.runner(fake).run()
        self.assertEqual(len(os.listdir(self.queue.pending)), 2)

    def test_bad_request_moves_job_to_failed(self):
        fake = FakeVenice(chat_error=(400, {"error": "bad param"}))
        self.add_jobs(2)
        summary = self.runner(fake).run()
        self.assertEqual(summary["failed"], 2)
        self.assertEqual(len(os.listdir(self.queue.failed)), 2)

    def test_missing_model_spends_nothing(self):
        fake = FakeVenice()
        self.add_jobs(1)
        summary = self.runner(fake, config=dict(CONFIG, model="gone-model")).run()
        self.assertEqual(fake.chat_count(), 0)
        self.assertIn("not found", summary["stopped"])

    def test_dry_run_spends_nothing(self):
        fake = FakeVenice()
        self.add_jobs(3)
        summary = self.runner(fake).run(dry_run=True)
        self.assertEqual(fake.chat_count(), 0)
        self.assertEqual(summary["ran"], 3)
        self.assertEqual(len(os.listdir(self.queue.pending)), 3)

    def test_stops_close_to_reset(self):
        fake = FakeVenice()
        self.add_jobs(1)
        late = datetime(2026, 12, 17, 23, 58, tzinfo=timezone.utc)
        summary = self.runner(fake, now=late).run()
        self.assertEqual(fake.chat_count(), 0)
        self.assertEqual(summary["stopped"], "too close to reset")

    def test_lock_blocks_second_run(self):
        fake = FakeVenice()
        os.makedirs(os.path.join(self.home, "logs"))
        with RunLock(os.path.join(self.home, "logs", "night-shift.lock")):
            with self.assertRaises(RuntimeError):
                self.runner(fake).run()


class QueueAndPromptTests(Base):
    def test_priority_order(self):
        self.queue.add("faq", "goto.cruises", "later", priority=9)
        self.queue.add("faq", "goto.cruises", "first", priority=1)
        jobs, _ = self.queue.list_pending()
        self.assertEqual([j["topic"] for j in jobs], ["first", "later"])

    def test_bad_job_file_is_reported_not_run(self):
        with open(os.path.join(self.queue.pending, "broken.json"), "w") as fh:
            fh.write("{not json")
        jobs, problems = self.queue.list_pending()
        self.assertEqual(jobs, [])
        self.assertEqual(problems[0][0], "broken.json")

    def test_prompt_has_site_and_check_rule(self):
        msgs = build_messages({"type": "port_page", "site": "goto.cruises", "topic": "Cozumel"}, CONFIG)
        self.assertIn("a cruise site", msgs[0]["content"])
        self.assertIn("[CHECK]", msgs[0]["content"])
        self.assertIn("Cozumel", msgs[1]["content"])
        with self.assertRaises(ValueError):
            build_messages({"type": "nope", "site": "x", "topic": "y"}, CONFIG)


class CliTests(Base):
    def setUp(self):
        super().setUp()
        with open(os.path.join(self.home, "config.json"), "w") as fh:
            json.dump(CONFIG, fh)

    def test_env_file_never_overrides_existing(self):
        path = os.path.join(self.home, ".env")
        with open(path, "w") as fh:
            fh.write("# c\nVENICE_API_KEY=\"from-file\"\nOTHER=1\n")
        env = {"VENICE_API_KEY": "from-env"}
        load_env_file(path, env)
        self.assertEqual(env["VENICE_API_KEY"], "from-env")
        self.assertEqual(env["OTHER"], "1")

    def test_status_does_not_print_key_or_spend(self):
        fake = FakeVenice()
        out = []
        code = main(["--home", self.home, "status"], environ={"VENICE_API_KEY": "sk-secret-123"},
                    transport=fake, out=out.append)
        self.assertEqual(code, 0)
        self.assertNotIn("sk-secret-123", "\n".join(out))
        self.assertEqual(fake.chat_count(), 0)
        self.assertTrue(any("DIEM left" in line for line in out))

    def test_missing_key_message(self):
        with self.assertRaises(SystemExit) as ctx:
            main(["--home", self.home, "status"], environ={}, transport=FakeVenice(), out=lambda s: None)
        self.assertIn(".env", str(ctx.exception))

    def test_add_and_list(self):
        out = []
        main(["--home", self.home, "add", "--type", "ship_page", "--site", "goto.cruises",
              "--topic", "Icon of the Seas"], environ={}, out=out.append)
        main(["--home", self.home, "list"], environ={}, out=out.append)
        self.assertTrue(any("Icon of the Seas" in line for line in out))

    def test_add_rejects_unknown_type(self):
        out = []
        code = main(["--home", self.home, "add", "--type", "tweet", "--site", "x", "--topic", "y"],
                    environ={}, out=out.append)
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
