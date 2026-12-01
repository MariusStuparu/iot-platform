# Mailer

Scheduled email reporter that formats facts already stored in TimescaleDB into a daily insight digest and a monthly energy report.

## How It Fits

```
facts (llm-analyst, ml-analyst, fact engine) ──┐
                                               ├──▶ Mailer ──SMTP──▶ inbox
plug_energy_hourly (continuous aggregate) ─────┘    (daily + monthly)
```

> **The mailer is a pure formatter.** It runs no model and derives no new insight — every sentence in a daily
> email is a `facts.description` row that already exists. That keeps it off the CPU while llm-analyst is doing
> inference on the same Pi, and means an email can never disagree with the dashboard.

## Report Schedule

| Time (UTC)                      | Who         | What                                   |
|---------------------------------|-------------|----------------------------------------|
| 04:00 / 05:00 / 06:00           | llm-analyst | room digest / thermal / battery facts  |
| :15, :45 every 6h               | llm-analyst | anomaly insight facts                  |
| 07:00                           | archiver    | cold-storage export                    |
| **07:00 summer / 08:00 winter** | **mailer**  | **daily email (10:00 local)**          |
| **07:30 / 08:30, day 1**        | **mailer**  | **monthly energy email (10:30 local)** |

The mailer's send times are **local wall-clock in `MAIL_TZ`** (`MAIL_DAILY_HOUR` / `MAIL_DAILY_MINUTE`,
`MAIL_MONTHLY_HOUR` / `MAIL_MONTHLY_MINUTE`), so the email lands at 10:00 Bucharest time all year. Every other
scheduler here is fixed UTC. Until 2026-11-03 the mailer was too (`MAIL_DAILY_HOUR_UTC=7`), so after the October
fall-back the email turned up at 09:00. 10:00 local is always at least an hour after llm-analyst's 06:00 UTC run,
so every fact the email summarizes already exists. In summer it shares 07:00 UTC with the archiver's export.

### Daily email

- **Anomalies** — the `llm_anomaly_insight` narrative, then a table of the day's `ml_anomaly_*` detections
  (device, room, kind, score). Score is `IsolationForest.decision_function`: **lower is more anomalous**, which is
  why the query orders ascending. ml-analyst re-writes the same detection on every run, so one persistent anomaly
  produced 13 identical rows in a day and filled the table under `MAIL_ANOMALY_LIMIT`; the query keeps one row per
  (kind, device) with the worst score and a repeat count.
- **Batteries** — the `llm_battery_insight` prose plus the latest `ml_forecast_battery` per device (level, drain,
  days left, replace-by date), soonest first; devices with no measurable drain are omitted. Nothing is derived here —
  the old `avg_level / AVG(daily_drain > 0)` overstated drain several times (see `ml-analyst/README.md`).
- **Rooms** — `llm_room_digest` and `llm_room_thermal` grouped into one card per room. `DISTINCT ON` keeps the
  newest per (type, room) so a catch-up re-run of llm-analyst cannot duplicate a section.
- **Events** — counts per `fact_type` for everything that is not an `llm_%` fact.

The window is the **24 hours ending at send time**, not a calendar day — that is the window containing the same
morning's 04:00/05:00/06:00 facts. The subject carries the date; the body states the actual window.

### Monthly email

Per-appliance kWh for the last complete calendar month (in `Europe/Bucharest`) with a month-over-month delta, an
unmeasured-hours column, and inline charts.

**Energy is not a plain `SUM`.** Plug readings are ingested *on change only*, so an hour with no row means "power
unchanged since the last reading" — not zero, and not missing. Summing `avg_power` therefore drops every idle hour
and under-counts anything with a standing baseline (the fridge measured 44 kWh that way against ~54 kWh correctly).
The mailer instead reads `plug_energy_hourly`, which carries `last_power`, and gap-fills each empty hour with the
last reported wattage (LOCF). Three refinements make that safe:

- **The carry is capped at 24 hours.** Past that the plug is assumed offline rather than idle and those hours are
  counted as *unmeasured* instead of accruing phantom energy. Device 210 was removed from the circuit on
  2026-08-30; without the cap it would still be "consuming" its last wattage.
- **A partly-recorded previous month suppresses the comparison.** `plug_energy_hourly` can only be backfilled from
  raw `sensor_readings`, which are dropped at 30 days, so the month before it was created is incomplete. The delta
  column renders `partial` rather than announcing a ~200% jump that never happened.
- **The trend chart drops months more than 10% unmeasured**, so a partial month at the start of history does not
  read as a real fall in consumption.

## Email Structure

```
multipart/alternative
├── text/plain                     # complete fallback, not a stub
└── multipart/related
    ├── text/html
    └── image/png   Content-ID: <breakdown>, inline
```

`message.py` owns this nesting alone, because it is the easiest thing here to get subtly wrong and the easiest to
assert once isolated. Keep the whole message under ~102 KB — Gmail clips above that.

## Source Structure

```
mailer/
├── Dockerfile
├── pyproject.toml
└── src/
    ├── config.py    # pydantic-settings; splits SMTP_HOST's "host:port", parses MAIL_TO
    ├── schedule.py  # pure time math: _seconds_until, local month bounds, due_reports()
    ├── db.py        # asyncpg connect + the mailer_sent_reports claim table
    ├── queries.py   # read-only fetchers → frozen dataclasses (no formatting)
    ├── reports.py   # composes queries into DailyReport / MonthlyReport (no SQL, no HTML)
    ├── chart.py     # pure data → PNG bytes (Pillow)
    ├── render.py    # pure report → RenderedEmail(subject, html, text, images)
    ├── message.py   # RenderedEmail → EmailMessage (the MIME nesting)
    ├── smtp.py      # SmtpSender protocol, AioSmtpSender, LoggingSender (dry run)
    ├── runner.py    # claim → build → render → send → mark; everything injected
    └── main.py      # structlog, :9100 metrics, the sleep loop, signal handlers
```

`runner.py` is the only module that touches both the network and the database. Everything else is testable with
no I/O at all, which is why the suite needs no fixtures and no mock library.

## Configuration

Secrets come from `iot-secrets`; the rest are plain `value:` entries in `k8s/mailer.yaml`.

| Env Var | Default | Description |
|---------|---------|-------------|
| `POSTGRES_HOST/PORT/USER/PASSWORD/DB` | — | TimescaleDB credentials (secret) |
| `SMTP_HOST` | `localhost:465` | Carries **host:port** in one value, as Grafana consumes it (secret) |
| `SMTP_USER` / `SMTP_PASSWORD` / `SMTP_FROM` | — | Same credentials Grafana uses (secret) |
| `MAIL_TO` | — | Recipient(s), comma-separated (secret) |
| `SMTP_PORT` | `465` | Used only when `SMTP_HOST` carries no port |
| `SMTP_TLS_MODE` | `implicit` | `implicit` \| `starttls` \| `none` |
| `SMTP_TIMEOUT_SECONDS` | `30` | |
| `MAIL_TZ` | `Europe/Bucharest` | Calendar boundaries for the monthly report |
| `MAIL_DAILY_HOUR` / `MAIL_DAILY_MINUTE` | `10` / `0` | Local time in `MAIL_TZ` |
| `MAIL_MONTHLY_HOUR` / `MAIL_MONTHLY_MINUTE` / `MAIL_MONTHLY_DAY` | `10` / `30` / `1` | Local time in `MAIL_TZ` |
| `MAIL_MAX_CATCHUP_HOURS` | `12` | A report more overdue than this is dropped, not sent late |
| `MAIL_DRY_RUN` | `0` | `1` renders and logs without opening a socket |
| `MAIL_SUBJECT_PREFIX` | `[Home]` | |
| `MAIL_ANOMALY_LIMIT` | `15` | Rows in the ML anomaly table |
| `MAIL_CHART_ENABLED` | `1` | Kill switch for the PNG path |
| `MAIL_PLUG_DEVICE_IDS` | unset | Escape hatch; the aggregate already filters to PLUG devices |

## Monitoring

Metrics on port 9100, scraped via the `mailer-metrics` Service and the `iot-mailer` ServiceMonitor.

| Metric | Type | Description |
|--------|------|-------------|
| `mailer_last_run_timestamp_seconds` | Gauge | Last **completed tick**, including ticks that sent nothing |
| `mailer_runs_total` | Counter | Scheduler ticks attempted |
| `mailer_run_errors_total` | Counter | Reports that failed to build or send |
| `mailer_emails_sent_total{report_type}` | Counter | Messages handed to the SMTP server |
| `mailer_reports_skipped_total{report_type}` | Counter | Due reports already claimed |

Alerts in `k8s/prometheus-rules.yaml`: `MailerStale` (no completed tick in 25h) and `MailerSendFailed`
(`increase(mailer_run_errors_total[2h]) > 0`). Alertmanager is disabled cluster-wide, so these surface in the
Prometheus UI only — they do not send mail.

## Key Design Decisions

- **Pure formatter over `facts`** — no LLM call, no new analysis. See the note under *How It Fits*.
- **Claim-before-send dedupe, in `mailer_sent_reports`** — this is the one place the mailer departs from every
  other scheduled service here. The archiver's "run once on startup to catch up" is harmless because re-uploading
  a Parquet file is idempotent; re-sending an email is not. `claim_report` is an `INSERT ... ON CONFLICT DO
  NOTHING RETURNING`, and the order is claim → send → mark, making the failure mode **at-most-once**.
  `release_report` carries `AND sent_at IS NULL`: without that guard a crash after `mark_report_sent` would
  un-claim a *delivered* email and the next tick would send it twice.
- **`MAIL_MAX_CATCHUP_HOURS` bounds the catch-up** — a first deploy mid-month must not fire last month's energy
  report, and a pod down for a week must not send a week-old daily.
- **`mailer_last_run_timestamp` is set on every completed tick**, including ones where dedupe skipped — otherwise
  `MailerStale` would fire on every day nothing was due.
- **Monthly kWh comes from `plug_energy_hourly` with LOCF gap-filling, not from a plain `SUM` and not from the
  plugs' `energy` counters.** The counters reset to zero on re-pair and raw readings are dropped at 30 days, so a
  counter-delta cannot span a calendar month. A plain `SUM(avg_power)` is also wrong, for the subtler reason in
  *Monthly email* above. `plug_energy_hourly` exists precisely to carry `last_power` for the gap-fill; it is a
  second aggregate rather than a change to `plug_power_hourly` because a continuous aggregate's select list cannot
  be altered, and `plug_power_hourly` is still read by ml-analyst and the API.
- **Gaps are reported, never extrapolated.** An unmeasured hour is counted and shown, not scaled away. An earlier
  draft projected `kwh / coverage` to "correct" for gaps — that silently manufactures energy, and it mislabelled
  normal idle hours as missing, because on-change ingestion means most empty hours are idle rather than lost.
- **`plug_energy_hourly` deliberately omits `device_name` / `room_name`.** A continuous aggregate snapshots those
  per bucket, so a renamed device splits into two rows forever — devices 189 (`PLUG dryer` → `PLUG dryer+ac`) and
  210 (`PLUG tv` → `PLUG dell_charger`) each carry two names in `plug_power_hourly` today, and the report showed
  both as separate appliances until the name was joined from `devices` at query time instead.
- **"Metered appliances", never "total power".** Six plugs are not the house — lighting, oven, boiler and every
  unmetered circuit are invisible. The wording and footnote exist so the number is not read as a utility bill.
- **Month boundaries are computed in Python, not `date_trunc(... AT TIME ZONE ...)` in a `WHERE`.** That form is
  not sargable and would force a full scan of an aggregate with indefinite retention, and it cannot be tested
  without a database.
- **`devices` is the name authority**, not `llm-analyst/knowledge/*.json` — those files disagree with the live
  table on rooms for plugs 206 and 210.
- **Pillow, not matplotlib** — two chart shapes made of rectangles and labels do not justify numpy/contourpy/
  fonttools (~150 MB on arm64) plus a font-cache write on first run in a fresh container. `chart.py` is a pure
  `data → bytes` function, swappable in one file.
- **aiosmtplib, not `smtplib` in a thread** — sending twice a day, a blocked loop would be harmless; the deciding
  factor is that a thread holding a socket ignores `task.cancel()`, fighting the SIGTERM shutdown convention.
- **The SMTP credential is duplicated across namespaces on purpose.** Grafana's copy lives in `monitoring-secrets`
  (ns `monitoring`) and Secrets do not cross namespaces. Running the mailer in `monitoring` instead would need
  cross-namespace DB access and break every `app:` label and `just deploy` convention here. Change both or neither.

## Dependencies

aiosmtplib, asyncpg, pillow, prometheus-client, pydantic-settings, structlog, tzdata

## Build & Deploy

```bash
just build-deploy mailer
just logs mailer

# Render without sending: set MAIL_DRY_RUN=1 in k8s/mailer.yaml
# Force a send by clearing the claim (the period will be re-detected next tick):
kubectl -n iot exec statefulset/timescaledb -- psql -U iot_admin -d iot_sensors \
  -c "DELETE FROM mailer_sent_reports WHERE report_type = 'daily' AND period_key = '2026-09-24';"

# Inspect what has been sent
kubectl -n iot exec statefulset/timescaledb -- psql -U iot_admin -d iot_sensors \
  -c "SELECT report_type, period_key, claimed_at, sent_at, subject FROM mailer_sent_reports ORDER BY claimed_at DESC LIMIT 20;"
```

## Development

```bash
uv sync
uv run pytest mailer/tests -q

MAIL_DRY_RUN=1 POSTGRES_HOST=localhost MAIL_TO=me@example.com \
  uv run --package mailer python -m src.main
```
