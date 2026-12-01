# Resolve: alerts, diagnostics and actions — plan

Status: draft for review. Nothing here is built yet.

## Goal

LogShift's tagline is "Observe. Investigate. Resolve." The dashboard and log
explorer cover the first two. Resolve fills the sidebar slot that currently
says COMING SOON: LogShift should notice problems on its own, tell someone,
help them see why, and record what was done about it.

Done means:

- Rules are checked automatically every minute, without anyone having the
  dashboard open.
- A firing condition opens exactly one alert, and that alert closes itself
  once the condition clears.
- People can acknowledge, resolve and comment on alerts, and every change is
  kept on a timeline.
- Each alert shows the evidence behind it and links straight to the matching
  logs.

## What already exists to build on

| Signal | Source | Used for |
|---|---|---|
| Log levels per service and environment | `log_events` (indexed on `timestamp`, `service_name`, `level`) | Error-rate rule |
| Heartbeats | `services.last_heartbeat` (the `status` property treats more than 120 s as Down) | Missing-heartbeat rule |
| Disk usage | `InfrastructureMetric.disk_usage_percent` | Disk rule |
| An audit pattern | `LogDeletionAudit` | Model for the alert timeline |
| A permission pattern | `can_manage_logs` / `CanManageLogs` | Model for `can_manage_alerts` |
| A detail drawer | Event inspection drawer on the dashboard | Alert detail drawer |
| Theme tokens | `theme.css` | The new page works in light and dark from the start |

## 1. Data model (new Django app: `alerts`)

**`AlertRule`**

- `name`, `kind` (`error_rate` | `heartbeat_missing` | `disk_usage`), `enabled`
- `service_name`, `environment`: blank means every service or environment
- `severity` (`warning` | `critical`)
- `threshold` (float), whose meaning depends on the kind: an error-rate
  percentage, the heartbeat age in seconds, or the disk percentage
- `window_minutes` (error rate only)
- `min_events` (error rate only, so 1 error out of 1 log does not count as a
  100 % error rate)
- `created_by`, `created_at`, `updated_at`

**`Alert`**: one incident.

- `rule` (FK, `PROTECT`), plus a `scope_key` naming what it is about, e.g.
  `payment-service/production` or `disk:/`
- `status` (`firing` | `acknowledged` | `resolved`), `severity`, `title`,
  `summary`
- `observed_value` and `threshold`, copied at the moment it fires so later
  rule edits don't rewrite history
- `started_at`, `last_checked_at`, `resolved_at`
- `clear_streak`: consecutive clean checks, used for auto-resolve
- `acknowledged_by`, `acknowledged_at`, `resolved_by` (null means it resolved
  on its own)
- A partial unique constraint on `(rule, scope_key)` where the status is not
  `resolved`, so the database itself prevents duplicate open alerts

**`AlertEvent`**: the timeline, and the audit trail.

- `alert` (FK), `kind` (`fired` | `acknowledged` | `resolved` |
  `auto_resolved` | `note`)
- `actor` (nullable), `actor_username`, `at`, `detail` (JSON)

**`AlertWorkerStatus`**: a single row.

- `last_run_at`, `last_duration_ms`, `last_error`
- The UI uses it to warn when the checker itself has stopped. A silent alert
  system is worse than none.

Alerts store copies of what they need and have no foreign keys to
`log_events`, so log deletion and future retention can never break an alert.

## 2. Evaluation

Each rule kind has an evaluator that returns a list of
`(scope_key, observed_value, breached, evidence)` entries.

- **error_rate**: one aggregate query per rule over
  `timestamp >= now - window`, grouped by `service_name` and `environment`.
  It counts `ERROR` and `CRITICAL` against the total. A group counts as
  breached when the total is at least `min_events` and the error percentage
  is at least `threshold`.
- **heartbeat_missing**: every `Service` row matching the rule's filters. It
  is breached when the last heartbeat is older than `threshold` seconds.
- **disk_usage**: the latest `InfrastructureMetric`. It is breached when
  `disk_usage_percent` is at least `threshold`.

Lifecycle on each check:

```text
breached + no open alert        → create Alert(firing), AlertEvent(fired), notify() hook
breached + open alert           → update observed_value/last_checked_at, clear_streak = 0
not breached + open alert       → clear_streak += 1
clear_streak >= 2               → status = resolved, AlertEvent(auto_resolved), notify() hook
```

- Acknowledging marks that someone is on it. An acknowledged alert still
  auto-resolves.
- Manually resolving an alert whose condition is still true is allowed. If
  the next check still finds a breach, a new alert opens, which is the honest
  outcome.

**Running it:** a management command, `python manage.py run_alert_worker
--interval 60`, deployed as a **separate `alerts` service in both compose
files**. It uses the same image and tag as `web` with a different `command`.

- Every check runs under `pg_try_advisory_lock`, so two workers (a restart
  overlap, or a future scale-out) never check at the same time.
- `python manage.py evaluate_alerts --once` runs one check, for tests and
  manual runs.
- *Why a container rather than host cron:* it ships with the image, restarts
  with compose, needs nothing set up on the EC2 host, and moves unchanged to
  GCP.

## 3. Notifications: not in v1

Decided: no outbound notifications for now. Alerts are seen on the Resolve
page and the sidebar badge.

To keep adding them later cheap, the lifecycle code calls a single
`notify(alert, event)` hook at fire and resolve. In v1 it does nothing. A
webhook (Slack or Discord) or email sender can be dropped in behind it later
without touching the evaluator.

## 4. API (session auth, same style as the existing dashboard APIs)

| Method and path | Who | Purpose |
|---|---|---|
| `GET /api/v1/alerts/?status=&severity=&service=` | signed in | List, paginated |
| `GET /api/v1/alerts/summary/` | signed in | Open counts by severity, worker freshness |
| `GET /api/v1/alerts/<id>/` | signed in | Detail, timeline and diagnostics |
| `POST /api/v1/alerts/<id>/acknowledge/` | signed in | Acknowledge |
| `POST /api/v1/alerts/<id>/resolve/` | signed in | Resolve, with an optional note |
| `POST /api/v1/alerts/<id>/notes/` | signed in | Add a note |
| `GET/POST /api/v1/alert-rules/`, `PATCH /api/v1/alert-rules/<id>/` | `can_manage_alerts` (staff + `alerts.change_alertrule`) | Manage rules |

Every endpoint requires CSRF on POST and PATCH and uses a `log_query`-style
throttle scope.

## 5. The Resolve page (`/resolve/`)

- **Sidebar**: the COMING SOON item becomes a real link with a badge showing
  open alerts. The count comes from the summary endpoint on every page.
- **Header strip**:
  - counts of critical, warning and acknowledged alerts
  - "Checked 23 s ago" from `AlertWorkerStatus`, turning into a visible
    warning when it is older than 3 minutes
- **Open tab**: firing and acknowledged alerts, critical first and then
  newest. Each row shows severity, title, scope, observed value against the
  threshold, and how long it has been open.
- **History tab**: resolved alerts, filterable by service and date.
- **Alert drawer** (same pattern as the event inspection drawer):
  - **Diagnostics**, depending on the rule kind:
    - *Error rate:* errors against total over time for that service in the
      window, the top error `event_type`s and messages, and a few sample
      events.
    - *Heartbeat:* the last heartbeat and last activity time, and whether
      logs are still arriving (sending logs without heartbeats points to a
      different problem than being fully down).
    - *Disk:* recent usage readings and the rate of growth.
  - **Actions**: Acknowledge, Resolve with a note, Add a note, and **View
    matching logs**.
  - **Timeline**: every `AlertEvent`, with the actor and time.
- **Rules tab** (managers only): a table of rules with an enable toggle, an
  edit form for thresholds and filters, and a "would fire right now?" preview
  that runs the evaluator without saving anything.
- **Dashboard**: an "Open alerts" KPI card that links to `/resolve/`.

**Required change to the explorer:** "View matching logs" needs the dashboard
to read its filters (`service`, `environment`, `level`, `time_range`) from the
URL on load and keep the URL updated when they change. That is also useful on
its own, because filtered views become shareable.

## 6. Default rules (data migration)

| Rule | Kind | Threshold | Severity |
|---|---|---|---|
| High error rate | error_rate, all services, 5 min, at least 10 events | ≥ 20 % | critical |
| Elevated error rate | error_rate, all services, 15 min, at least 20 events | ≥ 10 % | warning |
| Service down | heartbeat_missing, all | > 120 s | critical |
| Disk filling | disk_usage | ≥ 85 % | warning |
| Disk almost full | disk_usage | ≥ 95 % | critical |

## 7. Testing

- **Evaluators:** each kind, with fixed times. Cover the `min_events` guard,
  service and environment filters, and the "all services" fan-out.
- **Lifecycle:**
  - a breach opens exactly one alert
  - a repeated breach does not create a duplicate (the constraint is also
    tested directly)
  - acknowledging does not stop auto-resolve
  - the condition clearing twice auto-resolves the alert
  - a manual resolve followed by a further breach opens a new alert
- **Worker:** the advisory lock skips a check when it is held, and errors are
  recorded in `AlertWorkerStatus` instead of crashing the loop.
- **API:** requires sign-in, CSRF, rule permissions, and validation (unknown
  kind, negative threshold).
- **Pages:** `/resolve/` renders for signed-in users, the Rules tab is hidden
  from non-managers, and the theme attributes are present.

## 8. Delivery in milestones (each one can be shipped alone)

1. **Engine:**
   - the `alerts` app, models and migrations, plus the default rules
   - the evaluators, the `evaluate_alerts` command, and Django admin
     registration
   - tests
   - Usable through the admin alone.
2. **Worker and deployment:**
   - `run_alert_worker`, `AlertWorkerStatus` and the advisory lock
   - the `alerts` service in both compose files
   - checking that `deploy.sh` brings it up after `migrate`
   - README updates
3. **API and Resolve page:**
   - the endpoints, `/resolve/` with its tabs and drawer, the sidebar badge
     and the KPI card
4. **Diagnostics and deep links:**
   - the per-kind diagnostics in the drawer
   - explorer filters in the URL
   - "View matching logs"

## Decisions

- **Notifications in v1:** none. Decided; see section 3.

## Open decisions

1. **Who can acknowledge and resolve?** Any signed-in user, or staff only.
   Recommendation: any signed-in user, with every action on the timeline.
   Rule editing stays staff-only.
2. **Worker placement:** a compose service, as recommended, or host cron like
   `duckdns-update.sh`.

## Out of scope for this phase

- Log retention and backups. They are separate items on the list, but alerts
  are designed not to depend on log rows.
- Outbound notifications (webhook, email). The `notify()` hook is ready
  for them.
- Free-text or regex "log match" rules, anomaly detection, and on-call
  schedules or escalation.
