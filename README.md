# Laptop test harness

The project includes a MySQL schema, reporting queries, a Python ticket/test
editor and discovery API, and PowerShell checkout and polling helpers. A
Windows test execution runner is not implemented yet; see
`server/README.md` for the polling contract.

## Documentation

- [REST API reference](API.md): endpoints, schemas, errors, and client discovery.
- [Database reference](DATABASE.md): tables, constraints, migrations, and backups.
- [Web and client operating guide](server/README.md): ticket/test workflows,
  polling, GitLab, checkout, and tests.

The web UI and management API have **no built-in authentication**. The client
API requires HTTPS and a shared key, but that does not protect the management
routes. Keep the service on a trusted host or put suitable access controls in
front of it before making it network-accessible.

## Rootless Docker on Debian

The included user service targets Debian's `docker.io` package and its
`/usr/share/docker.io/contrib/dockerd-rootless.sh` script. It runs separately
from an existing rootful Docker daemon and does not change the default Docker
context. A rootful daemon remains accessible to users who already have its
permissions; adding a rootless daemon does not remove that access.

On the Debian VM (or this machine), have an administrator install `docker.io`,
`docker-cli`, the Docker Compose plugin, `uidmap`, `rootlesskit`, `slirp4netns`,
and `dbus-user-session`. Use compatible Debian packages; do not replace an
existing rootful Docker installation without checking package conflicts. The
user needs at least 65,536 subordinate IDs in both `/etc/subuid` and
`/etc/subgid`, enabled unprivileged user namespaces, and a working systemd user
session. For startup without an active login, an administrator must enable
lingering for that user with `loginctl enable-linger USER`.

As the non-root deployment user, from this directory, install and start the
user service, then create a dedicated context (do not overwrite an existing
service or context with the same name):

```sh
test ! -e ~/.config/systemd/user/docker-rootless.service && \
  install -Dm644 docker-rootless.service ~/.config/systemd/user/docker-rootless.service
systemctl --user daemon-reload
systemctl --user enable --now docker-rootless.service
docker context create harness-rootless --docker "host=unix:///run/user/$(id -u)/docker.sock"
docker --context harness-rootless info
```

Confirm that the security options in `docker info` include `rootless`. This
service file is specific to Debian's `docker.io`; other Docker distributions
may place the rootless script elsewhere.

Create password files outside the project, without overwriting existing ones,
and start MySQL:

```sh
umask 077
mkdir -p ~/.config/test-harness
(set -C; openssl rand -base64 36 > ~/.config/test-harness/mysql-root-password)
(set -C; openssl rand -base64 36 > ~/.config/test-harness/mysql-web-password)
export MYSQL_ROOT_PASSWORD_FILE="$HOME/.config/test-harness/mysql-root-password"
export MYSQL_WEB_PASSWORD_FILE="$HOME/.config/test-harness/mysql-web-password"
docker --context harness-rootless compose up -d mysql
docker --context harness-rootless compose exec -e MYSQL_HISTFILE=/dev/null mysql mysql -u root -p test_harness
```

Wait for MySQL initialization if the connection is not yet ready. The last
command prompts for the root password stored in its file. Keep both files
private and back them up securely. Set both password file variables in each
shell before running Compose commands.

The Compose stack does **not** create `harness_web`. In that administrative
MySQL session, create `harness_web` for host `%` with the password stored in
`MYSQL_WEB_PASSWORD_FILE`, then grant the following privileges:

```sql
GRANT SELECT, INSERT, UPDATE, DELETE ON test_harness.Tickets TO 'harness_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON test_harness.Models TO 'harness_web'@'%';
GRANT SELECT, INSERT, DELETE ON test_harness.TicketModels TO 'harness_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON test_harness.Tests TO 'harness_web'@'%';
GRANT SELECT, INSERT, DELETE ON test_harness.TestTickets TO 'harness_web'@'%';
GRANT SELECT ON test_harness.Reports TO 'harness_web'@'%';
```

For example, the account can be created interactively with MySQL's
`CREATE USER 'harness_web'@'%' IDENTIFIED BY '<web password>';`, replacing the
placeholder with the actual password. Use a private administrative session,
avoid recording the statement in shell history or logs, and escape any
characters required by MySQL string-literal syntax. `MYSQL_HISTFILE=/dev/null`
disables the MySQL client's history for the command above. Do not put
credentials in source files or command-line arguments. A separate account with
appropriate permissions is needed for writing reports.

Exit MySQL and start the web server:

```sh
docker --context harness-rootless compose up -d --build server
```

MySQL publishes no host
port; access it through `compose exec`. The editor listens on
`http://127.0.0.1:8000/`. MySQL's data is persistent in the Compose `mysql_data`
volume. The image imports `schema.sql` only when initializing an empty data
directory; changing that file does not migrate an existing database. Do not
remove the volume unless intentionally deleting the database. The MySQL
password environment setting also applies only on first initialization.

## Configuration

The Compose file supplies the MySQL connection settings. For GitLab and remote
client configuration, copy [.env.example](.env.example) to `.env` without
overwriting an existing file, restrict its permissions (for example
`chmod 600 .env`), and replace the example values. Recreate the server container
after changes. `.env` contains secrets and must not be committed or shared.

| Variable | Purpose / default |
|---|---|
| `MYSQL_ROOT_PASSWORD_FILE` | Absolute host path to the MySQL root password file; required by Compose. Used on first database initialization. |
| `MYSQL_WEB_PASSWORD_FILE` | Absolute host path to the web-account password file; defaults to `$HOME/.config/test-harness/mysql-web-password`. Must match the MySQL account. |
| `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER` | Flask MySQL connection. Defaults: `mysql`, `3306`, `test_harness`, `harness_web`. Compose sets host, name, and user. |
| `DB_PASSWORD_FILE` | File readable by Flask containing the web password; Compose supplies `/run/secrets/mysql_web_password`. Required. |
| `GITLAB_URL` | HTTPS base URL for self-hosted GitLab; no credentials, query, or fragment. |
| `GITLAB_PROJECT` | Repository namespace/project path, including any parent groups. |
| `GITLAB_BRANCH` | Script branch; default `main`. |
| `GITLAB_SCRIPT_DIR` | Relative script directory in the repository; default `scripts`. |
| `GITLAB_READ_TOKEN`, `GITLAB_WRITE_TOKEN` | Separate GitLab tokens; the read token is also returned to authorized checkout clients. See the [operating guide](server/README.md#gitlab-scripts-and-client-checkout). |
| `CLIENT_PRE_SHARED_KEY` | Shared client key, at least 32 UTF-8 bytes. No usable key is configured by default. |
| `APP_TRUSTED_HOSTS` | Comma-separated accepted request hosts; default `localhost,127.0.0.1,[::1]`. |
| `TRUST_HTTPS_PROXY` | Set to `true` only behind a trusted TLS proxy that overwrites `X-Forwarded-Proto` and is the only route to Flask; default `false`. |

Compose binds Flask to `127.0.0.1:8000` and does not provide TLS or remote
access. Configure a trusted TLS reverse proxy, certificate trust, hostname,
network routing, and access controls before connecting Windows clients.
Configure GitLab separately before script listing, upload, or checkout.

## Common operations and troubleshooting

With the password file variables set, inspect the stack without exposing
credentials:

```sh
docker --context harness-rootless compose ps
docker --context harness-rootless compose logs --tail=100 server
docker --context harness-rootless compose logs --tail=100 mysql
```

- A database error can mean MySQL is not ready, the password/account does not
  match, required grants are missing, or an existing database needs migration.
  The RSA extra in `server/requirements.txt` supports MySQL's default
  authentication.
- A GitLab error can indicate missing configuration, an untrusted HTTPS
  certificate, inaccessible project/branch, or insufficient token privileges.
  Inspect server logs without disclosing tokens.
- Client endpoints reject HTTP. A `client_auth_not_configured` response means
  the server key is missing or shorter than 32 bytes; `unauthorized` means the
  supplied key does not match.
- Back up data before upgrades; see [DATABASE.md](DATABASE.md). Changing
  `schema.sql` or password environment variables does not migrate or
  reinitialize an existing MySQL volume.

For local development, create a Python virtual environment and install the
same requirements as the container. Docker's image uses Python 3.13:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r server/requirements.txt
.venv/bin/python -m unittest discover -s server -p 'test_*.py'
pwsh -NoLogo -NoProfile -File client/test-poll-tests.ps1
pwsh -NoLogo -NoProfile -File client/test-checkout.ps1
```

The Python suite uses mocks and does not migrate or alter a live database. The
PowerShell checks require PowerShell (`pwsh`) and mock network and Git
operations; they do not prove
interoperability with a real GitLab instance or Windows device.

## Manual database setup

Use MySQL 8.0.16 or later (not MariaDB or Microsoft SQL Server); earlier MySQL
versions do not enforce `CHECK` constraints. Create a database and configure a
MySQL client connection with an account allowed to create tables and indexes.
Run the following against that empty database:

```sh
mysql --database=test_harness < schema.sql
mysql --database=test_harness < reporting.sql
```

Provide connection settings and credentials through your MySQL client
configuration or other secure deployment mechanism; do not put passwords in
these files. The schema is an initial creation script, not a migration or an
idempotent setup script.

## Data conventions

- Timestamps are Unix epoch seconds stored as signed `BIGINT` values.
- A ticket's `type` is exactly `manual` or `auto`. Its `payload` contains
  manual instructions or a path/URL to a PowerShell script, respectively.
- Tickets have a required `title` and optional `comments`. Existing installations
  need the one-time `migrations/002_ticket_details.sql` migration after a backup.
- Tests group tickets by image version. Published tests advertise model-specific
  revisions through the authenticated client discovery endpoint. Existing
  installations need `migrations/004_tests.sql` after a backup.
- Reports have exactly `PASS` or `FAIL` status. `comments` is optional, as
  selected for this initial schema. A ticket cannot be deleted while tests or
  reports reference it; deleting a report deletes its evidence records.
- `file_url` stores the path or URL of external evidence, not the file itself.
  Deleting a report does **not** delete the corresponding files from storage.
  Keep large logs as external evidence; the report log columns are `TEXT` and
  are intended for smaller captured output or notes.
- Laptop models are managed in the `Models` lookup table. A ticket can target
  selected models through `TicketModels` or all current and future models via
  `all_models`. Reports record the actual tested `laptop_model`. Renames
  cascade, and models used by tickets or reports cannot be deleted. Apply the
  numbered migrations in order to existing databases after a backup. The five
  exact names have not been supplied.
- The reporting queries include only executions with reports. Percentages are
  calculated from report counts, not from distinct tickets.
