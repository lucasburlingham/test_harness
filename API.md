# REST API reference

This reference describes the endpoints implemented by the Flask server. For
installation, configuration, and security, see [README.md](README.md) and
[server/README.md](server/README.md). For tables and migration details, see
[DATABASE.md](DATABASE.md).

## Conventions and security

- The default local base URL is `http://127.0.0.1:8000`. Paths below are
  relative to the base URL. IDs are positive integers.
- Management routes under `/api/tickets`, `/api/models`, and `/api/tests` have
  **no built-in authentication or authorization**. Restrict access to the
  web UI and management API before exposing the service. They are not protected
  by the client key.
- `/api/client/*` requires HTTPS and an `X-Client-Key` header matching
  `CLIENT_PRE_SHARED_KEY`. The configured key must be at least 32 UTF-8 bytes.
  Compose exposes Flask over loopback HTTP only; a properly configured trusted
  TLS proxy is needed for remote clients. Do not send the key over HTTP.
- JSON request bodies use `Content-Type: application/json`. JSON successes
  return `application/json`. Unless stated otherwise, PUT is a **full
  replacement**, not a partial update. Unknown ticket and test fields are
  rejected. The maximum HTTP request body is 2 MiB.
- API write requests that include an `Origin` header must match the request's
  scheme and host, including port. API clients without `Origin` are permitted.
  Configured trusted-host restrictions still apply. The UI's form endpoints
  require a matching Origin or Referer.
- Responses include `Cache-Control: no-store`. Timestamps are Unix epoch
  seconds; UI dates are displayed in UTC. Lists are not paginated.
- The HTMX UI also sends form-encoded requests with `HX-Request: true` to
  ticket/model PUT endpoints and receives HTML fragments. The JSON contracts
  below describe ordinary API clients, not the HTMX representation.

### Errors

Ordinary API errors use this shape; `details` is present only when provided:

```json
{
  "error": {
    "code": "validation_error",
    "message": "Correct the indicated fields.",
    "details": {"title": "Enter a ticket title."}
  }
}
```

| HTTP | Typical codes and meaning |
|---|---|
| 400 | `invalid_json`, `validation_error`, or `bad_request`: malformed input or invalid fields. |
| 401 | `unauthorized`: missing or incorrect client key. |
| 403 | `https_required` for client routes over HTTP, or `invalid_origin` for a rejected Origin. |
| 404 | `not_found`, `ticket_not_found`, `model_not_found`, `test_not_found`, or `test_not_available`. |
| 409 | `duplicate_model`, `ticket_in_use`, or `test_changed`. A stale discovery revision also returns `test_changed`. |
| 413 | `request_entity_too_large`: request exceeds the application limit. |
| 415 | `unsupported_media_type`: JSON was required. |
| 500 | `database_error` or `internal_error`: check server logs. |
| 503 | `database_unavailable`, `server_configuration_error`, `client_auth_not_configured`, or `gitlab_error`. |

Unexpected database and server details are logged rather than returned to the
caller. With `HX-Request: true`, some errors are HTML rather than this JSON
shape. A missing resource may be checked after validation, so an invalid body
can return 400 before an otherwise applicable 404.

## Endpoint index

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/models` | List models. |
| PUT | `/api/models/{model_id}` | Rename a model. |
| GET | `/api/tickets` | List tickets. |
| POST | `/api/tickets` | Create a ticket. |
| GET | `/api/tickets/{ticket_id}` | Get a ticket. |
| PUT | `/api/tickets/{ticket_id}` | Replace ticket fields. |
| DELETE | `/api/tickets/{ticket_id}` | Delete an unused ticket. |
| GET | `/api/tests` | List test definitions. |
| POST | `/api/tests` | Create a test definition. |
| GET | `/api/tests/{test_id}` | Get a test definition. |
| PUT | `/api/tests/{test_id}` | Replace a test definition. |
| DELETE | `/api/tests/{test_id}` | Delete a test definition. |
| GET | `/api/client/tests` | Discover published tests and model revisions. |
| GET | `/api/client/tests/{test_id}/tickets` | Fetch model/image-specific work. |
| POST | `/api/client/checkout` | Resolve a GitLab commit and receive clone credentials. |

There are no JSON endpoints to create or delete models, manage scripts, or
create/read reports or evidence. Model creation/deletion and script commits
are available through the UI. Reports and evidence currently require database
access; there is no report submission API or test execution runner.

### Example: list models and create a ticket

These commands use the unauthenticated **local-only** management API. The POST
creates a real ticket; replace the example model with a name already in the
model list.

```sh
BASE=http://127.0.0.1:8000
curl --fail-with-body "$BASE/api/models"
curl --fail-with-body -X POST "$BASE/api/tickets" \
  -H 'Content-Type: application/json' \
  -d '{"title":"Display check","type":"manual","payload":"Check display","laptop_models":["Model A"]}'
```

### Example: client discovery with PowerShell

Run this only after provisioning TLS, the shared key, and a published test.
The model and image version are examples and must match exactly. The script
does not execute tickets or record results.

```powershell
$base = 'https://harness.example'
$image = 'build-1'
$model = 'Model A'
$headers = @{ 'X-Client-Key' = $env:HARNESS_CLIENT_KEY }
$catalog = Invoke-RestMethod -Uri "$base/api/client/tests" -Headers $headers -MaximumRedirection 0
foreach ($test in $catalog.tests) {
    if ($test.image_version -cne $image) { continue }
    foreach ($target in $test.models) {
        if ($target.laptop_model -cne $model) { continue }
        $query = 'image_version={0}&laptop_model={1}&revision={2}' -f `
            [uri]::EscapeDataString($image), [uri]::EscapeDataString($model), $target.revision
        $uri = "$base/api/client/tests/$($test.test_id)/tickets?$query"
        Invoke-RestMethod -Uri $uri -Headers $headers -MaximumRedirection 0
    }
}
```

Keep the key out of source files and logs. A production runner must handle
errors and persist its own completion state as described below. The bundled
[polling helper](client/poll-tests.ps1) implements discovery and retrieval.

## Models

### GET `/api/models`

Returns models ordered by name:

```json
{"models": [{"model_id": 1, "name": "Model A"}]}
```

An empty table returns `{"models": []}`.

### PUT `/api/models/{model_id}`

Request: exactly one `name` field, a nonblank string of at most 255 characters.
The name is trimmed. Existing ticket associations and report model names
follow a rename.

```json
{"name": "Model A revised"}
```

Success `200`:

```json
{"model": {"model_id": 1, "name": "Model A revised"}}
```

Returns 400 for an invalid body/name, 404 for a missing ID, or 409
`duplicate_model` if the name already exists.

## Tickets

### Ticket input

| Field | Requirement |
|---|---|
| `title` | Required nonblank string, at most 255 characters after trimming. |
| `type` | Required, exactly `manual` or `auto`. |
| `payload` | Required nonblank string, at most 65,535 UTF-8 bytes. Manual: instructions. Auto: path or URL ending in `.ps1`, ignoring a query string or fragment. |
| `comments` | Optional string or `null`, at most 65,535 UTF-8 bytes. Empty string becomes `null`. |
| `laptop_models` | Array of existing model names. Required unless `all_models` is true or the legacy single-model field is used. Duplicates are removed. |
| `all_models` | Optional boolean, default `false`. When true, individual model selections are ignored and future models are included. |
| `laptop_model` | Legacy alternative accepting one existing model name; used when `laptop_models` is absent or `null`. |

Strings must contain valid Unicode. Title, payload, and model names are trimmed.
If `laptop_models` is supplied as a non-null array, it takes precedence over
`laptop_model`. When `all_models` is true, the supplied array is still checked
for valid string values but is not saved.

For example:

```json
{
  "title": "Check display",
  "type": "manual",
  "payload": "Verify that the display is working.",
  "comments": null,
  "laptop_models": ["Model A", "Model B"],
  "all_models": false
}
```

A ticket response contains:

```json
{
  "ticket_id": 7,
  "date_time": 1700000000,
  "title": "Check display",
  "type": "manual",
  "payload": "Verify that the display is working.",
  "comments": null,
  "all_models": false,
  "laptop_models": ["Model A", "Model B"],
  "laptop_model": null
}
```

`date_time` is assigned by the server at creation. `laptop_model` in a response
is the name only for a single explicitly selected model; otherwise it is `null`.
For an all-model ticket, `laptop_models` is empty and `all_models` is true.

### GET `/api/tickets`

Returns `200` and `{"tickets": [ticket, ...]}`, ordered by descending ticket
ID. The array can be empty.

### GET `/api/tickets/{ticket_id}`

Returns `200` and `{"ticket": ticket}` or 404 `ticket_not_found`.

### POST `/api/tickets`

Send a ticket input object. Returns `201`, `{"ticket": ticket}`, and a
`Location: /api/tickets/{ticket_id}` header. Unknown models return 400.

### PUT `/api/tickets/{ticket_id}`

Send the full ticket input object. Returns `200` and `{"ticket": ticket}`.
The creation timestamp is unchanged. Returns 404 for a missing ticket.
Changing ticket content or model targeting can change published test revisions.

### DELETE `/api/tickets/{ticket_id}`

Returns `200` and `{"message": "Ticket deleted."}`. Returns 404 for a
missing ticket and 409 `ticket_in_use` when tests or reports refer to it.

## Test definitions

A test groups existing tickets for one image version. The input is:

```json
{
  "name": "Smoke test",
  "image_version": "build-1",
  "enabled": false,
  "ticket_ids": [7, 8]
}
```

`name` and `image_version` are required nonblank strings of at most 255
characters after trimming. `enabled` is an optional boolean defaulting to
false. `ticket_ids` is a required nonempty array of existing positive integer
IDs; duplicate IDs are removed. At least one ticket is required even for a
draft. Unknown fields or IDs are rejected.

A returned definition has this shape:

```json
{
  "test_id": 3,
  "name": "Smoke test",
  "image_version": "build-1",
  "enabled": true,
  "generation": 2,
  "tickets": [
    {
      "ticket_id": 7,
      "title": "Check display",
      "type": "manual",
      "payload": "Verify that the display is working.",
      "comments": null,
      "all_models": true,
      "laptop_models": ["Model A", "Model B"]
    }
  ]
}
```

Unlike the ticket API, the `laptop_models` array within a test definition
expands an all-model ticket to the **currently defined** models. Tickets are
ordered by ascending ID. `generation` increments when the definition is
updated or its publication state changes; it is not the client revision.

### GET `/api/tests`

Returns `200` and `{"tests": [test, ...]}`, ordered by ascending test ID.
Both published and unpublished definitions are included.

### GET `/api/tests/{test_id}`

Returns `200` and `{"test": test}` or 404 `test_not_found`.

### POST `/api/tests`

Send the full input object. Returns `201`, `{"test": test}`, and
`Location: /api/tests/{test_id}`. An unknown ticket gives 400. A test created
with `enabled: true` is immediately published.

### PUT `/api/tests/{test_id}`

Send the full input object. Returns `200` and `{"test": test}`, or 404 if
the ID does not exist. Every successful update increments `generation`, even
if values are unchanged. Updating a published test therefore produces new
model revisions; it can also publish or pause it by changing `enabled`.
Repeating a PUT with the same values requests another generation. The web UI
also offers publish, pause, and rerun actions.

### DELETE `/api/tests/{test_id}`

Returns `200` and `{"message": "Test deleted."}`, or 404 if missing.
Associated test-ticket links are removed; the tickets and reports remain.

## Client discovery

Each request in this section requires HTTPS and `X-Client-Key`. Only enabled
tests with at least one currently targeted model appear. Discovery is
read-only: it neither assigns nor claims work and does not prevent two devices
from running the same test.

### GET `/api/client/tests`

Returns `200`:

```json
{
  "tests": [{
    "test_id": 3,
    "name": "Smoke test",
    "image_version": "build-1",
    "models": [{
      "laptop_model": "Model A",
      "revision": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    }]
  }]
}
```

The revision above is illustrative. Compare image and laptop model names
exactly, including case. `tests` is empty if nothing is available. The response
does not contain ticket payloads; use the next endpoint.

### GET `/api/client/tests/{test_id}/tickets`

Required query parameters:

| Parameter | Value |
|---|---|
| `image_version` | Exact published image version, 1–255 characters. |
| `laptop_model` | Exact model name, 1–255 characters. |
| `revision` | The matching model's 64-character lowercase hexadecimal revision from discovery. |

URL-encode query values. For example, with an illustrative revision:

```text
/api/client/tests/3/tickets?image_version=build-1&laptop_model=Model%20A&revision=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
```

Success `200`:

```json
{
  "test_id": 3,
  "name": "Smoke test",
  "image_version": "build-1",
  "laptop_model": "Model A",
  "revision": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "tickets": [{
    "ticket_id": 7,
    "title": "Check display",
    "type": "manual",
    "payload": "Verify that the display is working.",
    "comments": null
  }]
}
```

Only tickets applicable to that model are included, in ascending ticket ID
order. A missing/invalid parameter gives 400, an unpublished or unmatched
test/image/model gives 404 `test_not_available`, and a stale revision gives
409 `test_changed`; poll discovery again after 404 or 409.

Revisions change on test saves and publish/rerun operations, and when
applicable ticket data changes. They do **not** track script content changes
in GitLab. An all-model ticket includes future models; adding an unrelated
model does not itself change existing models' revisions.

The client must persist completed `(test_id, image_version, laptop_model,
revision)` values per device and decide how to resume incomplete work. Polling
does not implement acknowledgements, completion records, or exactly-once
execution. Manual tickets require a person.

### POST `/api/client/checkout`

Resolve a GitLab revision for checkout. Request:

```json
{"image_version": "build-1", "commit_hash": "0123456789abcdef0123456789abcdef01234567"}
```

`image_version` is required, nonblank, and at most 255 characters after
trimming. `commit_hash` is optional: omit it, use `null`, or use an empty
string to resolve the configured branch tip. A supplied hash must be exactly
40 hexadecimal characters. The image is returned as context; it does not
select a branch or ticket.

Success `200`:

```json
{
  "clone_url": "https://gitlab.example.internal/group/project.git",
  "clone_username": "oauth2",
  "commit_hash": "0123456789abcdef0123456789abcdef01234567",
  "gitlab_token": "<configured read token>",
  "image_version": "build-1"
}
```

The configured **shared read token** is returned to every authorized client.
Do not log the response or send it to untrusted clients. GitLab configuration,
connectivity, or token failures return 503 `gitlab_error`. See the
[checkout helper](client/checkout.ps1) and [operating guide](server/README.md)
for its limitations and secure deployment requirements.
