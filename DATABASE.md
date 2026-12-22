# Database reference and operations

The schema targets MySQL 8.0.16 or later; the supplied Compose stack uses
MySQL 8.4. It is not a Microsoft SQL Server or MariaDB schema. Tables use
InnoDB and `utf8mb4_0900_as_cs`. Run [schema.sql](schema.sql) **only for a new,
empty database**. The MySQL image imports it only when its data directory is
first initialized. Existing installations require the migrations below.

The Flask database account needs the grants listed in
[server/README.md](server/README.md). MySQL is not published on a host port by
the default Compose configuration. The application stores file paths for
evidence, not file contents.

## Tables

All IDs are auto-incrementing `BIGINT` primary keys unless otherwise noted.
Date/time values are Unix epoch seconds in `BIGINT`, not SQL datetime values.
Nullable columns can contain `NULL`; an API or UI may impose additional
validation beyond database constraints.

### Models

| Column | Description |
|---|---|
| `model_id` | Primary key. |
| `name` | Required `VARCHAR(255)`; unique model name. |

The five model names are not seeded. Manage them through the web UI. Renaming
a model cascades to `Reports.laptop_model`; ticket-model links use `model_id`.
A model referenced by a ticket or report cannot be deleted.

### Tickets and TicketModels

| Tickets column | Description |
|---|---|
| `ticket_id` | Primary key. |
| `date_time` | Required creation time in epoch seconds. |
| `title` | Required `VARCHAR(255)`. |
| `type` | Required, exactly `manual` or `auto`. |
| `payload` | Required `TEXT`: manual instructions or a PowerShell path/URL. |
| `comments` | Optional `TEXT`. |
| `all_models` | Required 0/1 flag; 1 targets current and future models. |

`TicketModels` links a ticket and a model by `(ticket_id, model_id)` primary
key. Ticket deletion cascades to these links; model deletion is restricted
while links exist. The app normally stores no links for an all-model ticket.
Ticket deletion is restricted when a test or report references it.

### Tests and TestTickets

| Tests column | Description |
|---|---|
| `test_id` | Primary key. |
| `name` | Required `VARCHAR(255)`. |
| `image_version` | Required `VARCHAR(255)`, matched exactly by clients. |
| `enabled` | Required 0/1 flag; only enabled tests are advertised. Defaults to 0. |
| `generation` | Required `BIGINT`, initially 1; incremented by app changes, publish/pause, and rerun. |

`TestTickets` has the composite key `(test_id, ticket_id)`. Deleting a test
deletes its links but not its tickets; a referenced ticket cannot be deleted.
The app requires at least one ticket per test. Client revisions additionally
depend on each model's applicable ticket content, not just `generation`; see
the [API reference](API.md#client-discovery).

### Reports

Each row records one ticket execution. There is currently no report-writing
UI or REST API; a separate trusted process/database account must create reports.

| Column | Description |
|---|---|
| `report_id` | Primary key. |
| `ticket_id` | Required foreign key to `Tickets`; deletion of a referenced ticket is restricted. |
| `executed_at` | Required finish time in epoch seconds. |
| `duration_sec` | Optional `INT` duration in seconds. |
| `status` | Required, exactly `PASS` or `FAIL`. |
| `exit_code` | Optional `INT`, typically null for manual tests. |
| `output_log` | Optional `TEXT` for smaller output or notes. |
| `error_log` | Optional `TEXT` for smaller stderr/exception details. |
| `comments` | Optional `TEXT` observations. |
| `image_version` | Required `VARCHAR(255)` image build. |
| `laptop_model` | Required `VARCHAR(255)` foreign key to `Models.name`: the actual model tested. |
| `device_serial` | Optional `VARCHAR(255)` serial or hostname. |
| `executed_by` | Required `VARCHAR(255)` tester or service account. |

Indexes exist on `ticket_id` and `executed_at`. Image version is a text value,
not a separate lookup table or foreign key. The schema does not record a test
ID or revision on reports, and does not enforce that a report model matches
the ticket's current targets. The dashboard displays the ticket's current
title, so edits can change historical labels. Renames of model names cascade
to reports. The database does not enforce nonnegative durations, exit-code
semantics, or comment requirements beyond the definitions above.

### ReportEvidence

| Column | Description |
|---|---|
| `evidence_id` | Primary key. |
| `report_id` | Required foreign key to `Reports`; indexed, with `ON DELETE CASCADE`. |
| `file_type` | Required: `TEXT`, `SCREENSHOT`, or `BOTH`. |
| `file_name` | Required `VARCHAR(255)`. |
| `mime_type` | Optional `VARCHAR(255)`. |
| `file_url` | Required `TEXT` path or URL to external storage. |
| `uploaded_at` | Required epoch timestamp. |
| `uploaded_by` | Optional `VARCHAR(255)`. |

Deleting a report removes its evidence rows, **not** files in external
storage. The schema does not check whether a referenced file exists.

## Reporting

[reporting.sql](reporting.sql) contains read-only counts and PASS/FAIL rates
by model and image version, by model, and by image version. Only reports are
counted; a ticket without a report is not counted. Percentages use report
counts, not distinct ticket counts. The web dashboard filters individual
reports; it does not expose a JSON report API.

## Upgrading an existing database

Back up first and apply only migrations not already applied, in order:

1. `migrations/001_models.sql`: create `Models`, preserve existing model names,
   and add the original ticket foreign key.
2. `migrations/002_ticket_details.sql`: add titles and comments; give existing
   tickets a `Ticket <id>` title.
3. `migrations/003_multiple_models.sql`: copy ticket models into `TicketModels`,
   populate each existing report's actual model from its then-current ticket,
   add `all_models`, and remove `Tickets.laptop_model`. Historical reports
   inherit the ticket's model at migration time; earlier changes cannot be
   reconstructed from this schema.
4. `migrations/004_tests.sql`: create `Tests` and `TestTickets`.

These are one-time scripts, not idempotent migrations or a migration tracking
system. MySQL DDL commits implicitly: if a migration fails, inspect the schema
and data for completed steps before any retry. Do not apply these scripts to a
database created from the current `schema.sql`.

For the default Compose stack, migrations are not mounted into the container.
After making a backup, copy the required file into the MySQL container, connect
interactively as an administrator with `mysql -u root -p test_harness`, and
use MySQL's `source` command for that copied file. Verify the resulting schema
and data and update web-account grants before starting the new server. Use
`docker --context harness-rootless compose ps -q mysql` to identify the
container when using Docker's `cp` command. Remove only the specific temporary
migration file after it is no longer needed.

## Backup and recovery

Protect backups: they contain ticket instructions, reports, and potentially
sensitive paths. Stop writers or coordinate a consistent backup. For InnoDB,
an administrator can use `mysqldump --single-transaction --no-tablespaces`
with credentials supplied through an interactive prompt or protected MySQL
client configuration, not command-line passwords. Preserve the dump outside
the Docker volume with restrictive permissions and verify it by restoring to a
**separate empty database**. Test recovery procedures before relying on them.

Restoring over an existing database can destroy current data; inspect the dump
and make a fresh backup before any authorized restore. Back up external
evidence files separately: the SQL dump contains only their paths. Do not
remove the Compose volume as a routine reset.
