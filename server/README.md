# Web and client operating guide

See the [project setup](../README.md), [REST API reference](../API.md), and
[database reference](../DATABASE.md) for deployment, endpoint contracts, and
schema operations.

The Flask-rendered ticket page is an editable table. Edit cells and save one
row at a time in place using the locally served HTMX library; the final row
creates a new ticket. Filtering or leaving the page discards unsaved edits.
Deletions require confirmation and are rejected if tests or reports reference
the ticket. Editing a ticket also changes the ticket information associated
with its existing reports.
Tickets require a title and can have optional comments. Dates are displayed in
UTC while the database and JSON API continue to use epoch seconds. To switch
between manual instructions and an automated script, choose the new type and
save once to change the input, then enter instructions or select a script and
save again. The previous instructions or path are cleared when switching type.

Use **Manage laptop models** to add, rename, or delete models. Ticket model
checkboxes are populated from this database table, and `/api/models` lists
its entries. Check the models you want, or check **All models** to include all
current and future models. If All is selected alongside individual models,
All takes precedence. Renaming a model updates
ticket and report labels; models referenced by tickets or reports cannot be
deleted. The five exact models have not been supplied, so add them through
the management page.

Main pages are `/` (tickets), `/models`, `/scripts`, `/tests`, and `/results`.
The HTML forms use server-rendered pages, with locally bundled HTMX for
in-place ticket and model updates. A page refresh or navigation discards
unsaved edits.

## Tests and client discovery

Open **Manage tests** to create a named test for an exact image version and
select one or more existing tickets. Tests start as drafts unless the publish
box is checked. Publish, pause, edit, request a rerun, or delete them from the
test page. Removing a test does not delete its tickets or reports; tickets in
tests cannot be deleted. Each model receives only tickets that target it,
including tickets targeting all current and future models. Tickets are returned
in ascending ticket ID order. Manual tickets are instructions for a human and
must not be treated as executable scripts.

The client endpoints require HTTPS and the same `X-Client-Key` used by checkout:

1. Poll `GET /api/client/tests`. The response is `{"tests": [...]}`; each
   published, targeted test has `test_id`, `name`, `image_version`, and a
   `models` array of `{"laptop_model": "...", "revision": "..."}`. An empty
   list means no currently published work.
2. For each matching image version and model, request
   `GET /api/client/tests/{test_id}/tickets?image_version=...&laptop_model=...&revision=...`
   using URL-encoded values and that model's revision. The response includes
   the revision and the matching `tickets` array with each ticket's ID, title,
   type, payload, and comments. A 404 means the test is no longer available for
   that image/model; a 409 `test_changed` means poll again.
3. Keep a durable per-device record of completed `(test_id, laptop_model,
   image_version, revision)` values. Do not mark work complete before it
   finishes. Polling is read-only and does not claim work; multiple devices
   matching the same model can each run it. After a crash, unfinished work may
   repeat. This is not an exactly-once or centrally coordinated scheduler.

Saving a test, publishing it, or selecting **Request rerun** changes its
revision. Editing an applicable ticket also changes the revision for affected
models, so clients that have completed the previous revision will see new work.
Adding a model affects global tickets without restarting unrelated models'
revisions. These revisions describe ticket metadata and targeting, not GitLab
file contents: a change to a script at the same path does not itself cause a
rerun. Explicitly request a rerun when needed, and coordinate the GitLab commit
used by clients.

The PowerShell helper can poll and retrieve matching work:

```powershell
.\client\poll-tests.ps1 -ServerUrl https://harness.example -ImageVersion 'build-1' -LaptopModel 'Model A' -Once
```

Set `HARNESS_CLIENT_KEY` in the process environment first. Omit `-Once` to
poll every five seconds, or use `-IntervalSeconds` to change the interval. The
helper emits matching work on every poll; it does not mark, deduplicate, or
execute it. It stops on request errors, including 409; a supervising client
should report the error and poll again. The checkout and polling helpers do not
execute tests, record completion, or submit reports. A Windows runner must
implement that workflow, handle manual tickets explicitly, and record results.
The management endpoints `/api/tests`
and `/api/tests/<id>` also provide JSON GET/POST/PUT/DELETE for test definitions
(`name`, `image_version`, `enabled`, and `ticket_ids`). Like the web UI, these
management endpoints have no built-in authentication; protect them separately
before exposing the service.

The **Results dashboard** displays recorded reports grouped by image version.
Filter by checking image versions, laptop models, and PASS/FAIL; leaving a
category unchecked includes all its values. Titles are sorted A to Z within
each image, or Z to A if reverse order is checked. Select **Apply filters** to
update the page.
The dashboard uses the model recorded on each report, not a ticket's current
model selection. Each execution is shown separately; ticket titles reflect
their current values. Editing uses the bundled HTMX JavaScript without a CDN.
HTMX sends form-encoded PUT requests and receives HTML row fragments; the same
ticket and model PUT endpoints accept and return JSON for API clients.
HTMX 4.0.2 is bundled in `static` with its upstream license; Node.js and npm
are not needed to build or run the server.

With the existing Python server running, open <http://127.0.0.1:8000/>.
The API and database must be configured and reachable; a failed connection is
shown on the page. The PyMySQL RSA extra in `requirements.txt` is needed for
MySQL's default authentication.

Existing databases created before the model table need
`migrations/001_models.sql` applied once after a backup. It copies existing
ticket model names before adding the foreign key. MySQL DDL commits implicitly:
if the migration fails, inspect completed steps before retrying. Grant the web
account `SELECT`, `INSERT`, `UPDATE`, and `DELETE` on `test_harness.Models`;
the web account also needs its existing permissions on `Tickets`.
Apply `migrations/002_ticket_details.sql` once after backing up an existing
database; it gives existing tickets a `Ticket <id>` title and NULL comments.
MySQL DDL commits implicitly, so inspect completed steps before any retry.
Apply `migrations/003_multiple_models.sql` after 002 and a fresh backup. It
copies each existing ticket's model into `TicketModels`, copies that model to
existing reports, and removes `Tickets.laptop_model`. New reports must record
the actual tested `laptop_model`. Grant the web account `SELECT`, `INSERT`,
and `DELETE` on `test_harness.TicketModels`. On a fresh database, create
`harness_web` using the password in `MYSQL_WEB_PASSWORD_FILE`, and grant it
`SELECT`, `INSERT`, `UPDATE`, and `DELETE` on `test_harness.Tickets` and
`test_harness.Models`, plus the `TicketModels` privileges above. Grant
`SELECT` on `test_harness.Reports` for the results dashboard, including on
existing installations. Provision the account and password through a secure
MySQL administrative session; do not put
the password in a command line or source file.
Apply `migrations/004_tests.sql` once after 003 and a backup. Grant the web
account `SELECT`, `INSERT`, `UPDATE`, and `DELETE` on `test_harness.Tests`
and `SELECT`, `INSERT`, and `DELETE` on `test_harness.TestTickets`.

## GitLab scripts and client checkout

The GitLab project is not configured by default. Copy the project-root
`.env.example` to `.env`, restrict access to that file, and set the variables
for your self-hosted GitLab project. Use a valid HTTPS URL with a certificate
trusted by the container, a `namespace/project` path, and the branch (default
`main`) in an initialized repository. The script directory defaults to
`scripts`. Recreate the server container after changing `.env`. Never commit
the `.env` file.

Configure two **different**, project-scoped GitLab tokens: `GITLAB_READ_TOKEN`
needs `read_api` and `read_repository` to list scripts, resolve commits, and
clone; `GITLAB_WRITE_TOKEN` needs permission to use the commits API and write
to the configured branch. GitLab's `api` scope grants broad project access,
so limit its role, lifetime, and project. The scripts page creates new files
as commits; it does not overwrite existing files or execute them. Use either
the upload form or the text editor. Files must be nonempty `.ps1` files of at
most 1 MiB; filenames may contain letters, numbers, spaces, dots, underscores,
and hyphens, must start with a letter or number, and are limited to 200
characters including `.ps1`. Files are created in the
configured directory. The page displays the repository-relative `.ps1` path
and commit ID. Automated tickets select these paths. Previously saved paths
remain available for existing tickets. Only publish and run scripts from
trusted authors; the server does not audit or execute script contents.

`POST /api/client/checkout` requires HTTPS, the pre-shared key in the
`X-Client-Key` header, and JSON with required `image_version` and optional
full 40-character `commit_hash`. Omit the hash to resolve the current tip of
the configured branch. The JSON response contains `clone_url`, `clone_username`, resolved
`commit_hash`, `image_version`, and the configured **read token**. The image
version is returned as context, not used to select a branch or ticket.

On a trusted Windows client with Git and PowerShell installed, set
`HARNESS_CLIENT_KEY` in the process environment and run:

```powershell
.\client\checkout.ps1 -ServerUrl https://harness.example -ImageVersion 'build-1' -Destination C:\tests\checkout
```

Optionally add `-CommitHash` with a full 40-character commit ID. The destination
must not exist. The helper clones and checks out the resolved commit detached;
it does not poll for tickets or execute scripts. It disables HTTP and Git redirects,
requires certificate verification, and restores temporary Git environment
settings after checkout. Trust the server and GitLab certificates on the client.

Generate the shared key using a cryptographically secure random generator; it
must be at least 32 bytes. All authorized devices receive the
same configured read token: provision only trusted test clients, rotate the
key and token when needed, and avoid logging either. The server refuses
checkout requests over HTTP. For a TLS-terminating reverse proxy, set
`TRUST_HTTPS_PROXY=true` **only** when the Flask port is reachable solely by a
trusted proxy that overwrites `X-Forwarded-Proto`; otherwise that header can be
forged. Set `APP_TRUSTED_HOSTS` to the intended hostnames. The default local
HTTP service is suitable for trying the editor only, not client checkout.
The web UI has no authentication; protect it with access controls before
making it available on a network. Keep the write token server-side.

The JSON ticket create/update endpoints require `title`, `type`, `payload`,
and either `laptop_models` (an array of existing model names) or
`all_models: true`; `comments` is optional. When `all_models` is true the
individual selection is ignored. For compatibility, `laptop_model` accepts a
single model instead of the array. Responses include `laptop_models` and
`all_models`, and include the legacy `laptop_model` only as a single model
name or `null` for multi-model or All targets.

## Tests

Run `python -m unittest discover -s server -p 'test_*.py'` from the project
directory with the server dependencies installed. Tests mock database access
and do not modify the database. Run the mocked PowerShell helper checks with
`pwsh -NoLogo -NoProfile -File client/test-checkout.ps1` and
`pwsh -NoLogo -NoProfile -File client/test-poll-tests.ps1`.
