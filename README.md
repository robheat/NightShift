# Night Shift

Spends the DIEM allowance you'd otherwise lose at the 00:00 UTC reset on content drafts for
goto.cruises and jupiter.com. Drafts land in `drafts/` for you to review. Nothing is ever
published or posted.

## How it stays safe

- **Leftover DIEM only.** Before every job it re-reads your balance from Venice
  (`GET /billing/balance`) and runs the job only if its worst-case cost fits in what's left after
  a safety margin (the larger of 0.25 DIEM or 5% of your daily allocation). Worst case = the
  whole prompt plus the maximum answer length at the model's DIEM price, padded by 25%.
- **Never USD.** If Venice says requests would be paid in anything but DIEM, it stops.
  (Venice spends DIEM first, then credits, then USD, so this check matters.)
- **Only near the reset.** It spends only in the last 120 minutes before 00:00 UTC and stops
  5 minutes before, so it never eats tomorrow's allowance. `--now` skips the time check but
  not the money checks.
- **Extra brakes:** `max_jobs_per_run` (25) and an optional `max_diem_per_run`.
- **Key stays local.** The key is read from `VENICE_API_KEY` in the environment or a `.env` file
  next to `config.json`. It's never printed or logged. `.env` is in `.gitignore`.
- Web search is turned off on every request, so there are no extra search charges.

Recommended extra brake: in Venice's API settings, make a key just for Night Shift and set its
Epoch Consumption Limit in DIEM.

## Setup on Windows

1. Install Python 3.10 or newer from python.org (tick "Add python.exe to PATH"). No other
   packages are needed.
2. Get the code: `git clone https://github.com/robheat/NightShift.git "D:\Night Shift"`, or
   download the ZIP from GitHub and unpack it there.
3. Copy `.env.example` to `.env` and put your Venice API key after `VENICE_API_KEY=`.
4. Open a terminal in the folder and check it:

```
python -m nightshift status
```

That shows DIEM left, what Night Shift could spend, the next reset and the queue. It spends nothing.

5. See what a run would do, still spending nothing:

```
python -m nightshift run --dry-run --now
```

6. Run it for real (only spends inside the window, or anytime with `--now`):

```
python -m nightshift run
```

## Schedule it nightly

The reset is 7 PM Eastern in winter and 8 PM in summer. A daily run at 6:30 PM local time falls
inside the 2-hour window all year. In a terminal opened in the folder:

```
schtasks /Create /TN "Night Shift" /TR "\"%CD%\run_night_shift.bat\"" /SC DAILY /ST 18:30
```

The PC has to be on and awake at that time. Output goes to `logs\run.log`; every job's
tokens and cost go to `logs\ledger.csv`.

## The queue

Jobs are small JSON files in `jobs\pending`. Lower `priority` runs first. Finished jobs move to
`jobs\done` (with the draft's name and cost), rejected ones to `jobs\failed`. Starter jobs are
included: 12 goto.cruises port pages that had no draft yet as of Dec 17 (Caribbean first,
then four Mediterranean ports), a first-cruise FAQ and two jupiter.com pages. Delete any you
don't want.

```
python -m nightshift add --type port_page --site goto.cruises --topic "Cozumel, Mexico cruise port" --priority 1
python -m nightshift list
```

Job types: `port_page`, `ship_page`, `faq`, `local_event`, `local_guide`, `custom`
(`custom` sends your topic text as the whole instruction).

Each draft starts with `status: DRAFT`, the model, tokens and cost. The writer is told to put
`[CHECK]` after any fact that could be wrong (prices, hours, ship sizes, dates), so search for
`[CHECK]` before publishing.

## Settings (config.json)

- `model`: Venice model id. Default `claude-sonnet-5-5`. Cheaper: `claude-haiku-5-5`.
- `margin_diem`, `margin_pct`: how much to leave unspent.
- `window_minutes`, `stop_minutes_before_reset`: when it may spend.
- `max_jobs_per_run`, `max_diem_per_run`: per-run brakes (`null` = no DIEM cap beyond leftovers).
- `max_completion_tokens`: per-type answer length, for example `{"faq": 1500}`.
- `sites`: the description and house style given to the writer for each site.

## Tests

```
python -m unittest discover -s tests -t .
```

28 tests run against a fake Venice API. They cover the margin, the USD guard, the time window,
re-reading the balance between jobs, 402 and busy errors, drafts, the ledger and the CLI.
