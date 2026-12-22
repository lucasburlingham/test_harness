import hashlib
import hmac
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import pymysql
from flask import Flask, jsonify, redirect, render_template, request, url_for
from pymysql.cursors import DictCursor
from werkzeug.exceptions import BadRequest, HTTPException, SecurityError
from werkzeug.middleware.proxy_fix import ProxyFix

import gitlab_client


app = Flask(__name__, static_folder="static", static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024
app.config["TRUSTED_HOSTS"] = os.environ.get("APP_TRUSTED_HOSTS", "localhost,127.0.0.1,[::1]").split(",")
if os.environ.get("TRUST_HTTPS_PROXY", "false").lower() == "true":
    app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1)


@app.template_filter("epoch_datetime")
def epoch_datetime(timestamp):
    try:
        return datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    except (OverflowError, OSError, ValueError):
        return f"Invalid timestamp ({timestamp})"


def error_response(status, code, message, details=None):
    error = {"code": code, "message": message}
    if details is not None:
        error["details"] = details
    return jsonify(error=error), status


def connect_db():
    password = Path(os.environ["DB_PASSWORD_FILE"]).read_text(encoding="utf-8").rstrip("\r\n")
    return pymysql.connect(
        host=os.environ.get("DB_HOST", "mysql"),
        port=int(os.environ.get("DB_PORT", "3306")),
        user=os.environ.get("DB_USER", "harness_web"),
        password=password,
        database=os.environ.get("DB_NAME", "test_harness"),
        charset="utf8mb4",
        cursorclass=DictCursor,
        autocommit=True,
        connect_timeout=5,
    )


def validate_ticket(data):
    details = {}
    unknown = sorted(set(data) - {"title", "type", "payload", "comments", "laptop_model", "laptop_models", "all_models"})
    if unknown:
        details["unknown_fields"] = f"Unexpected fields: {', '.join(unknown)}."

    title = data.get("title")
    if not isinstance(title, str) or not title.strip():
        details["title"] = "Enter a ticket title."
    elif len(title.strip()) > 255 or any(0xD800 <= ord(char) <= 0xDFFF for char in title):
        details["title"] = "Title must be valid Unicode and at most 255 characters."
    mode = data.get("type")
    if not isinstance(mode, str) or mode not in ("manual", "auto"):
        details["type"] = "Choose 'manual' or 'auto'."
    payload = data.get("payload")
    if not isinstance(payload, str) or not payload.strip():
        details["payload"] = "Enter instructions or a PowerShell script path."
    elif any(0xD800 <= ord(char) <= 0xDFFF for char in payload):
        details["payload"] = "Payload contains invalid Unicode."
    elif len(payload.encode("utf-8")) > 65535:
        details["payload"] = "Payload must be at most 65,535 UTF-8 bytes."
    elif mode == "auto" and not payload.strip().split("?", 1)[0].split("#", 1)[0].lower().endswith(".ps1"):
        details["payload"] = "Automated tickets require a path or URL ending in .ps1."
    all_models = data.get("all_models", False)
    if not isinstance(all_models, bool):
        details["laptop_models"] = "all_models must be true or false."
    models = data.get("laptop_models")
    if models is None and "laptop_model" in data:
        models = [data["laptop_model"]]
    if models is None:
        models = []
    if not isinstance(models, list) or any(
        not isinstance(model, str) or not model.strip() or len(model.strip()) > 255
        or any(0xD800 <= ord(char) <= 0xDFFF for char in model)
        for model in models
    ):
        details["laptop_models"] = "Select valid laptop models."
    elif not all_models and not models:
        details["laptop_models"] = "Select at least one laptop model or all models."

    comments = data.get("comments")
    if comments is not None and not isinstance(comments, str):
        details["comments"] = "Comments must be text."
    elif isinstance(comments, str):
        if any(0xD800 <= ord(char) <= 0xDFFF for char in comments):
            details["comments"] = "Comments contain invalid Unicode."
        elif len(comments.encode("utf-8")) > 65535:
            details["comments"] = "Comments must be at most 65,535 UTF-8 bytes."

    if details:
        return None, details
    return {"title": title.strip(), "type": mode, "payload": payload.strip(),
            "comments": comments if comments else None, "all_models": all_models,
            "laptop_models": [] if all_models else list(dict.fromkeys(model.strip() for model in models))}, {}


def ticket_input():
    if not request.is_json:
        return None, error_response(415, "unsupported_media_type", "Send a JSON object with Content-Type: application/json.")
    try:
        data = request.get_json()
    except BadRequest:
        return None, error_response(400, "invalid_json", "The request body is not valid JSON.")
    if not isinstance(data, dict):
        return None, error_response(400, "invalid_json", "The JSON body must be an object.")
    ticket, details = validate_ticket(data)
    if details:
        return None, error_response(400, "validation_error", "Correct the indicated fields.", details)
    return ticket, None


def fetch_tickets():
    with connect_db() as connection:
        connection.begin()
        with connection.cursor() as cursor:
            cursor.execute("SELECT ticket_id, date_time, title, type, payload, comments, all_models FROM Tickets ORDER BY ticket_id DESC")
            tickets = cursor.fetchall()
            cursor.execute("SELECT tm.ticket_id, m.name FROM TicketModels tm JOIN Models m ON m.model_id = tm.model_id ORDER BY m.name")
            targets = cursor.fetchall()
            by_id = {ticket["ticket_id"]: ticket for ticket in tickets}
            for ticket in tickets:
                ticket["all_models"] = bool(ticket["all_models"])
                ticket["laptop_models"] = []
            for target in targets:
                if target["ticket_id"] in by_id:
                    by_id[target["ticket_id"]]["laptop_models"].append(target["name"])
            for ticket in tickets:
                ticket["laptop_model"] = ticket["laptop_models"][0] if not ticket["all_models"] and len(ticket["laptop_models"]) == 1 else None
            return tickets


def fetch_models():
    with connect_db() as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT model_id, name FROM Models ORDER BY name")
            return cursor.fetchall()


def fetch_test_definitions(test_id=None, enabled_only=False):
    with connect_db() as connection:
        with connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            connection.begin()
            filters = []
            params = []
            if test_id is not None:
                filters.append("test_id = %s")
                params.append(test_id)
            if enabled_only:
                filters.append("enabled = 1")
            where = " WHERE " + " AND ".join(filters) if filters else ""
            cursor.execute("SELECT test_id, name, image_version, enabled, generation FROM Tests" + where + " ORDER BY test_id", params)
            tests = cursor.fetchall()
            if not tests:
                return []
            by_id = {test["test_id"]: test for test in tests}
            for test in tests:
                test["enabled"] = bool(test["enabled"])
                test["tickets"] = []
            cursor.execute(
                "SELECT tt.test_id, t.ticket_id, t.title, t.type, t.payload, t.comments, t.all_models "
                "FROM TestTickets tt JOIN Tickets t ON t.ticket_id = tt.ticket_id ORDER BY tt.test_id, t.ticket_id"
            )
            tickets = cursor.fetchall()
            cursor.execute("SELECT tm.ticket_id, m.name FROM TicketModels tm JOIN Models m ON m.model_id = tm.model_id ORDER BY m.name")
            targets = {}
            for row in cursor.fetchall():
                targets.setdefault(row["ticket_id"], []).append(row["name"])
            cursor.execute("SELECT name FROM Models ORDER BY name")
            all_models = [row["name"] for row in cursor.fetchall()]
            for ticket in tickets:
                test = by_id.get(ticket.pop("test_id"))
                if test is None:
                    continue
                ticket["all_models"] = bool(ticket["all_models"])
                ticket["laptop_models"] = list(all_models if ticket["all_models"] else targets.get(ticket["ticket_id"], []))
                test["tickets"].append(ticket)
            return tests


def test_targets(test):
    targets = {}
    for ticket in test["tickets"]:
        for model in ticket["laptop_models"]:
            targets.setdefault(model, []).append({
                key: ticket[key] for key in ("ticket_id", "title", "type", "payload", "comments")
            })
    result = []
    for model, tickets in sorted(targets.items()):
        version = {
            "test_id": test["test_id"], "generation": test["generation"],
            "image_version": test["image_version"], "laptop_model": model, "tickets": tickets,
        }
        revision = hashlib.sha256(json.dumps(version, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
        result.append({"laptop_model": model, "revision": revision, "tickets": tickets})
    return result


def validate_test(data):
    errors = {}
    unknown = sorted(set(data) - {"name", "image_version", "enabled", "ticket_ids"})
    if unknown:
        errors["unknown_fields"] = f"Unexpected fields: {', '.join(unknown)}."
    for key, label in (("name", "test name"), ("image_version", "image version")):
        value = data.get(key)
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > 255 or any(0xD800 <= ord(char) <= 0xDFFF for char in value):
            errors[key] = f"Enter a valid {label} of at most 255 characters."
    enabled = data.get("enabled", False)
    if not isinstance(enabled, bool):
        errors["enabled"] = "Enabled must be true or false."
    ticket_ids = data.get("ticket_ids")
    if not isinstance(ticket_ids, list) or not ticket_ids or any(
        not isinstance(value, int) or isinstance(value, bool) or value < 1 or value > 9223372036854775807
        for value in ticket_ids
    ):
        errors["ticket_ids"] = "Select at least one valid ticket."
    if errors:
        return None, errors
    return {"name": data["name"].strip(), "image_version": data["image_version"].strip(),
            "enabled": enabled, "ticket_ids": list(dict.fromkeys(ticket_ids))}, {}


class UnknownTicketError(Exception):
    pass


def save_test(data, test_id=None):
    with connect_db() as connection:
        connection.begin()
        with connection.cursor() as cursor:
            if test_id is None:
                cursor.execute("INSERT INTO Tests (name, image_version, enabled) VALUES (%s, %s, %s)",
                               (data["name"], data["image_version"], data["enabled"]))
                test_id = cursor.lastrowid
            else:
                cursor.execute("UPDATE Tests SET name = %s, image_version = %s, enabled = %s, generation = generation + 1 WHERE test_id = %s",
                               (data["name"], data["image_version"], data["enabled"], test_id))
                if not cursor.rowcount:
                    connection.commit()
                    return None
                cursor.execute("DELETE FROM TestTickets WHERE test_id = %s", (test_id,))
            for ticket_id in data["ticket_ids"]:
                cursor.execute("INSERT INTO TestTickets (test_id, ticket_id) SELECT %s, ticket_id FROM Tickets WHERE ticket_id = %s", (test_id, ticket_id))
                if cursor.rowcount != 1:
                    raise UnknownTicketError("Select existing tickets.")
            connection.commit()
            return test_id


def fetch_results(image_versions, laptop_models, statuses, title_order):
    conditions = []
    parameters = []
    for column, values in (("r.image_version", image_versions), ("r.laptop_model", laptop_models), ("r.status", statuses)):
        if values:
            conditions.append(f"{column} IN ({', '.join(['%s'] * len(values))})")
            parameters.extend(values)
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    direction = "DESC" if title_order == "desc" else "ASC"
    with connect_db() as connection:
        connection.begin()
        with connection.cursor() as cursor:
            cursor.execute("SELECT DISTINCT image_version FROM Reports ORDER BY image_version")
            available_images = [row["image_version"] for row in cursor.fetchall()]
            cursor.execute("SELECT DISTINCT laptop_model FROM Reports ORDER BY laptop_model")
            available_models = [row["laptop_model"] for row in cursor.fetchall()]
            cursor.execute(
                "SELECT r.report_id, r.ticket_id, r.image_version, r.laptop_model, r.status, "
                "r.executed_at, r.duration_sec, r.exit_code, r.device_serial, r.executed_by, r.comments, t.title "
                "FROM Reports r JOIN Tickets t ON t.ticket_id = r.ticket_id" + where +
                f" ORDER BY r.image_version, t.title COLLATE utf8mb4_0900_ai_ci {direction}, "
                f"t.title {direction}, r.report_id DESC",
                parameters,
            )
            return available_images, available_models, cursor.fetchall()


def fetch_model(model_id):
    with connect_db() as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT model_id, name FROM Models WHERE model_id = %s", (model_id,))
            return cursor.fetchone()


def validate_model_name(name):
    if not isinstance(name, str) or not name.strip():
        return "Enter a laptop model name."
    if len(name.strip()) > 255:
        return "Laptop model name must be at most 255 characters."
    if any(0xD800 <= ord(char) <= 0xDFFF for char in name):
        return "Laptop model name contains invalid Unicode."
    return None


def fetch_ticket(ticket_id):
    with connect_db() as connection:
        connection.begin()
        with connection.cursor() as cursor:
            return fetch_ticket_cursor(cursor, ticket_id)


def fetch_ticket_cursor(cursor, ticket_id):
    cursor.execute("SELECT ticket_id, date_time, title, type, payload, comments, all_models FROM Tickets WHERE ticket_id = %s", (ticket_id,))
    ticket = cursor.fetchone()
    if ticket is not None:
        cursor.execute("SELECT m.name FROM TicketModels tm JOIN Models m ON m.model_id = tm.model_id WHERE tm.ticket_id = %s ORDER BY m.name", (ticket_id,))
        ticket["laptop_models"] = [row["name"] for row in cursor.fetchall()]
        ticket["all_models"] = bool(ticket["all_models"])
        ticket["laptop_model"] = ticket["laptop_models"][0] if not ticket["all_models"] and len(ticket["laptop_models"]) == 1 else None
    return ticket


class UnknownModelError(Exception):
    pass


def save_ticket_models(cursor, ticket_id, models):
    for model in models:
        cursor.execute(
            "INSERT INTO TicketModels (ticket_id, model_id) SELECT %s, model_id FROM Models WHERE name = %s",
            (ticket_id, model),
        )
        if cursor.rowcount != 1:
            raise UnknownModelError("Select existing laptop models.")


def insert_ticket(data):
    with connect_db() as connection:
        connection.begin()
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO Tickets (date_time, title, type, payload, comments, all_models) VALUES (%s, %s, %s, %s, %s, %s)",
                (int(time.time()), data["title"], data["type"], data["payload"], data["comments"], data["all_models"]),
            )
            ticket_id = cursor.lastrowid
            save_ticket_models(cursor, ticket_id, data["laptop_models"])
            result = fetch_ticket_cursor(cursor, ticket_id)
            connection.commit()
            return result


def save_ticket(ticket_id, data):
    with connect_db() as connection:
        connection.begin()
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE Tickets SET title = %s, type = %s, payload = %s, comments = %s, all_models = %s WHERE ticket_id = %s",
                (data["title"], data["type"], data["payload"], data["comments"], data["all_models"], ticket_id),
            )
            cursor.execute("SELECT ticket_id FROM Tickets WHERE ticket_id = %s", (ticket_id,))
            if cursor.fetchone() is None:
                connection.commit()
                return None
            cursor.execute("DELETE FROM TicketModels WHERE ticket_id = %s", (ticket_id,))
            save_ticket_models(cursor, ticket_id, data["laptop_models"])
            result = fetch_ticket_cursor(cursor, ticket_id)
            connection.commit()
            return result


def remove_ticket(ticket_id):
    with connect_db() as connection:
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM Tickets WHERE ticket_id = %s", (ticket_id,))
            return cursor.rowcount


def respond_error(status, code, message, details=None):
    if request.headers.get("HX-Request") == "true":
        return render_template("error.html", message=message), status, {"HX-Retarget": "body", "HX-Reswap": "innerHTML"}
    if request.path.startswith("/api/"):
        return error_response(status, code, message, details)
    return render_template("error.html", message=message), status


@app.before_request
def check_origin():
    if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
        return None
    origin = request.headers.get("Origin")
    if not origin and not request.path.startswith("/api/"):
        origin = request.headers.get("Referer")
        if not origin:
            return respond_error(403, "invalid_origin", "The form request must include an origin or referrer.")
    if origin:
        try:
            parsed = urlsplit(origin)
        except ValueError:
            return respond_error(403, "invalid_origin", "Requests from other origins are not allowed.")
        expected = urlsplit(request.host_url)
        if (parsed.scheme, parsed.netloc) != (expected.scheme, expected.netloc):
            return respond_error(403, "invalid_origin", "Requests from other origins are not allowed.")
    return None


@app.after_request
def security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.errorhandler(HTTPException)
def handle_http_error(exc):
    if isinstance(exc, SecurityError):
        if request.path.startswith("/api/"):
            return error_response(exc.code or 400, "untrusted_host", "The request Host header is not allowed.")
        return exc.description, exc.code or 400, {"Content-Type": "text/plain; charset=utf-8"}
    return respond_error(exc.code or 500, exc.name.lower().replace(" ", "_"), exc.description)


@app.errorhandler(pymysql.MySQLError)
def handle_database_error(exc):
    if isinstance(exc, pymysql.err.IntegrityError) and exc.args and exc.args[0] == 1451:
        if request.path.startswith("/models/"):
            return respond_error(409, "model_in_use", "This model is used by tickets or reports and cannot be deleted.")
        return respond_error(409, "ticket_in_use", "This ticket is used by tests or reports and cannot be deleted.")
    if isinstance(exc, pymysql.err.IntegrityError) and exc.args and exc.args[0] == 1452:
        if request.path.startswith(("/tests", "/api/tests")):
            return respond_error(400, "validation_error", "Select existing tickets.", {"ticket_ids": "Select existing tickets."})
        return respond_error(400, "validation_error", "Select an existing laptop model.", {"laptop_model": "Select an existing laptop model."})
    app.logger.exception("Database request failed")
    if isinstance(exc, pymysql.err.OperationalError):
        return respond_error(503, "database_unavailable", "The database request failed. Check the database connection and server logs.")
    return respond_error(500, "database_error", "The database request failed. Check the server logs for details.")


@app.errorhandler(UnknownModelError)
def handle_unknown_model(exc):
    return respond_error(400, "validation_error", str(exc), {"laptop_models": str(exc)})


@app.errorhandler(UnknownTicketError)
def handle_unknown_ticket(exc):
    return respond_error(400, "validation_error", str(exc), {"ticket_ids": str(exc)})


@app.errorhandler(OSError)
def handle_os_error(exc):
    app.logger.exception("Server file access failed")
    return respond_error(503, "server_configuration_error", "A required server file could not be read. Check the server logs.")


@app.errorhandler(gitlab_client.GitLabError)
def handle_gitlab_error(exc):
    app.logger.warning("GitLab request failed: %s", exc)
    return respond_error(503, "gitlab_error", str(exc))


@app.errorhandler(Exception)
def handle_unexpected_error(exc):
    app.logger.exception("Unexpected server error")
    return respond_error(500, "internal_error", "An unexpected error occurred. Check the server logs.")


@app.get("/")
def index():
    return render_ticket_table()


@app.get("/tests")
def tests_page():
    tests = fetch_test_definitions()
    for test in tests:
        test["targets"] = test_targets(test)
    return render_template("tests.html", tests=tests, notice=request.args.get("notice", ""))


def render_test_form(test=None, draft=None, errors=None, status=200):
    if draft is None:
        draft = ({"name": test["name"], "image_version": test["image_version"], "enabled": test["enabled"],
                  "ticket_ids": [ticket["ticket_id"] for ticket in test["tickets"]]} if test else
                 {"name": "", "image_version": "", "enabled": False, "ticket_ids": []})
    return render_template("test_form.html", test=test, draft=draft, errors=errors or {}, tickets=fetch_tickets()), status


def test_form_input():
    ticket_ids = []
    for value in request.form.getlist("ticket_ids"):
        ticket_ids.append(int(value) if re.fullmatch(r"[0-9]{1,19}", value) else 0)
    return {"name": request.form.get("name", ""), "image_version": request.form.get("image_version", ""),
            "enabled": request.form.get("enabled") == "1", "ticket_ids": ticket_ids}


@app.get("/tests/new")
def new_test_page():
    return render_test_form()


@app.post("/tests")
def create_test_form():
    draft = test_form_input()
    data, errors = validate_test(draft)
    if errors:
        return render_test_form(draft=draft, errors=errors, status=400)
    try:
        save_test(data)
    except UnknownTicketError as exc:
        return render_test_form(draft=draft, errors={"ticket_ids": str(exc)}, status=400)
    return redirect(url_for("tests_page", notice="created"), code=303)


@app.get("/tests/<int:test_id>/edit")
def edit_test_page(test_id):
    tests = fetch_test_definitions(test_id)
    if not tests:
        return respond_error(404, "test_not_found", "No test exists with that ID.")
    return render_test_form(test=tests[0])


@app.post("/tests/<int:test_id>")
def update_test_form(test_id):
    tests = fetch_test_definitions(test_id)
    if not tests:
        return respond_error(404, "test_not_found", "No test exists with that ID.")
    draft = test_form_input()
    data, errors = validate_test(draft)
    if errors:
        return render_test_form(test=tests[0], draft=draft, errors=errors, status=400)
    try:
        saved = save_test(data, test_id)
    except UnknownTicketError as exc:
        return render_test_form(test=tests[0], draft=draft, errors={"ticket_ids": str(exc)}, status=400)
    if saved is None:
        return respond_error(404, "test_not_found", "No test exists with that ID.")
    return redirect(url_for("tests_page", notice="updated"), code=303)


@app.post("/tests/<int:test_id>/state")
def set_test_state(test_id):
    action = request.form.get("action")
    if action not in ("publish", "pause", "rerun"):
        return respond_error(400, "validation_error", "Choose publish, pause, or rerun.")
    with connect_db() as connection:
        with connection.cursor() as cursor:
            if action == "rerun":
                cursor.execute("UPDATE Tests SET generation = generation + 1 WHERE test_id = %s AND enabled = 1", (test_id,))
            else:
                cursor.execute("UPDATE Tests SET enabled = %s, generation = generation + 1 WHERE test_id = %s AND enabled = %s",
                               (action == "publish", test_id, action == "pause"))
            if not cursor.rowcount:
                cursor.execute("SELECT test_id FROM Tests WHERE test_id = %s", (test_id,))
                if cursor.fetchone() is None:
                    return respond_error(404, "test_not_found", "No test exists with that ID.")
                return respond_error(409, "test_state_conflict", "The test state changed. Reload the page and try again.")
    return redirect(url_for("tests_page", notice=action), code=303)


@app.get("/tests/<int:test_id>/delete")
def confirm_delete_test(test_id):
    tests = fetch_test_definitions(test_id)
    if not tests:
        return respond_error(404, "test_not_found", "No test exists with that ID.")
    return render_template("delete_test.html", test=tests[0])


@app.post("/tests/<int:test_id>/delete")
def delete_test_form(test_id):
    if not remove_test(test_id):
        return respond_error(404, "test_not_found", "No test exists with that ID.")
    return redirect(url_for("tests_page", notice="deleted"), code=303)


def remove_test(test_id):
    with connect_db() as connection:
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM Tests WHERE test_id = %s", (test_id,))
            return cursor.rowcount


@app.get("/results")
def results_page():
    images = request.args.getlist("image_version")
    models = request.args.getlist("laptop_model")
    statuses = request.args.getlist("status")
    title_order = request.args.get("title_order", "asc")
    if any(status not in ("PASS", "FAIL") for status in statuses) or title_order not in ("asc", "desc"):
        return respond_error(400, "validation_error", "Choose a valid status and title order.")
    image_versions, laptop_models, reports = fetch_results(images, models, statuses, title_order)
    return render_template(
        "results.html", image_versions=image_versions, laptop_models=laptop_models, reports=reports,
        selected_images=images, selected_models=models, selected_statuses=statuses, title_order=title_order,
    )


def render_ticket_table(draft=None, errors=None, ticket_id=None, status=200):
    tickets = fetch_tickets()
    query = request.args.get("q", "").strip()
    if query:
        tickets = [
            ticket for ticket in tickets
            if ticket["ticket_id"] == ticket_id or
            any(query.casefold() in (ticket[key] or "").casefold() for key in ("title", "type", "payload", "comments")) or
            any(query.casefold() in model.casefold() for model in ticket["laptop_models"]) or
            (ticket["all_models"] and query.casefold() in "all models")
        ]
    scripts = []
    script_error = None
    if any(ticket["type"] == "auto" for ticket in tickets) or (draft and draft.get("type") == "auto") or request.args.get("type") == "auto":
        try:
            scripts = gitlab_client.list_scripts()
        except gitlab_client.GitLabError as exc:
            script_error = str(exc)
    return render_template(
        "index.html", tickets=tickets, models=fetch_models(), query=query, draft=draft, errors=errors or {},
        editing_id=ticket_id, notice=request.args.get("notice", ""), scripts=scripts, script_error=script_error,
        new_type=request.args.get("type", "manual"),
    ), status


def render_ticket_row(ticket, values, errors, status=200, saved=False):
    scripts = []
    script_error = None
    if values["type"] == "auto":
        try:
            scripts = gitlab_client.list_scripts()
        except gitlab_client.GitLabError as exc:
            script_error = str(exc)
    return render_template(
        "_ticket_row.html", ticket=ticket, values=values, row_errors=errors, saved=saved,
        models=fetch_models(), scripts=scripts, script_error=script_error, query="",
    ), status


def ticket_form_draft():
    draft = {key: request.form.get(key, "") for key in ("title", "type", "payload", "comments")}
    errors = {}
    if len(request.form.getlist("type")) != 1:
        errors["type"] = "Select exactly one ticket type."
    if draft["type"] == "auto" and request.form.get("rendered_type") == "auto" and len(request.form.getlist("payload")) > 1:
        errors["payload"] = "Select exactly one script."
    targets = request.form.getlist("laptop_models")
    draft["all_models"] = "__all__" in targets
    draft["laptop_models"] = [value[6:] if value.startswith("model:") else "" for value in targets if value != "__all__"]
    return draft, errors


@app.post("/tickets")
def create_ticket_form():
    draft, form_errors = ticket_form_draft()
    if form_errors:
        return render_ticket_table(draft=draft, errors=form_errors, status=400)
    if request.form.get("rendered_type") != draft["type"]:
        draft["payload"] = ""
        return render_ticket_table(draft=draft, errors={"type": "Type changed. Enter the new instructions or script and save again."})
    ticket, details = validate_ticket(draft)
    if details:
        return render_ticket_table(draft=draft, errors=details, status=400)
    try:
        insert_ticket(ticket)
    except UnknownModelError as exc:
        return render_ticket_table(draft=draft, errors={"laptop_models": str(exc)}, status=400)
    return redirect(url_for("index", notice="created"), code=303)


@app.post("/tickets/<int:ticket_id>")
def update_ticket_form(ticket_id):
    draft, form_errors = ticket_form_draft()
    if form_errors:
        if fetch_ticket(ticket_id) is None:
            return respond_error(404, "ticket_not_found", "No ticket exists with that ID.")
        return render_ticket_table(draft=draft, errors=form_errors, ticket_id=ticket_id, status=400)
    if request.form.get("rendered_type") != draft["type"]:
        if fetch_ticket(ticket_id) is None:
            return respond_error(404, "ticket_not_found", "No ticket exists with that ID.")
        draft["payload"] = ""
        return render_ticket_table(draft=draft, errors={"type": "Type changed. Enter the new instructions or script and save again."}, ticket_id=ticket_id)
    ticket, details = validate_ticket(draft)
    if details:
        if fetch_ticket(ticket_id) is None:
            return respond_error(404, "ticket_not_found", "No ticket exists with that ID.")
        return render_ticket_table(draft=draft, errors=details, ticket_id=ticket_id, status=400)
    try:
        saved = save_ticket(ticket_id, ticket)
    except UnknownModelError as exc:
        return render_ticket_table(draft=draft, errors={"laptop_models": str(exc)}, ticket_id=ticket_id, status=400)
    if saved is None:
        return respond_error(404, "ticket_not_found", "No ticket exists with that ID.")
    return redirect(url_for("index", notice="updated"), code=303)


@app.get("/tickets/<int:ticket_id>/delete")
def confirm_delete_ticket(ticket_id):
    ticket = fetch_ticket(ticket_id)
    if ticket is None:
        return respond_error(404, "ticket_not_found", "No ticket exists with that ID.")
    return render_template("delete.html", ticket=ticket)


@app.post("/tickets/<int:ticket_id>/delete")
def delete_ticket_form(ticket_id):
    if not remove_ticket(ticket_id):
        return respond_error(404, "ticket_not_found", "No ticket exists with that ID.")
    return redirect(url_for("index", notice="deleted"), code=303)


@app.get("/models")
def models_page():
    return render_models()


def render_models(error=None, draft="", editing_id=None, status=200):
    return render_template(
        "models.html", models=fetch_models(), error=error, draft=draft,
        editing_id=editing_id, notice=request.args.get("notice", ""),
    ), status


@app.post("/models")
def create_model_form():
    name = request.form.get("name", "")
    error = validate_model_name(name)
    if error:
        return render_models(error=error, draft=name, status=400)
    try:
        with connect_db() as connection:
            with connection.cursor() as cursor:
                cursor.execute("INSERT INTO Models (name) VALUES (%s)", (name.strip(),))
    except pymysql.err.IntegrityError as exc:
        if not exc.args or exc.args[0] != 1062:
            raise
        return render_models(error="A model with that name already exists.", draft=name, status=409)
    return redirect(url_for("models_page", notice="created"), code=303)


@app.post("/models/<int:model_id>")
def update_model_form(model_id):
    name = request.form.get("name", "")
    error = validate_model_name(name)
    if error:
        if fetch_model(model_id) is None:
            return respond_error(404, "model_not_found", "No model exists with that ID.")
        return render_models(error=error, draft=name, editing_id=model_id, status=400)
    try:
        with connect_db() as connection:
            with connection.cursor() as cursor:
                cursor.execute("UPDATE Models SET name = %s WHERE model_id = %s", (name.strip(), model_id))
                cursor.execute("SELECT model_id FROM Models WHERE model_id = %s", (model_id,))
                model = cursor.fetchone()
    except pymysql.err.IntegrityError as exc:
        if not exc.args or exc.args[0] != 1062:
            raise
        return render_models(error="A model with that name already exists.", draft=name, editing_id=model_id, status=409)
    if model is None:
        return respond_error(404, "model_not_found", "No model exists with that ID.")
    return redirect(url_for("models_page", notice="updated"), code=303)


@app.get("/models/<int:model_id>/delete")
def confirm_delete_model(model_id):
    model = fetch_model(model_id)
    if model is None:
        return respond_error(404, "model_not_found", "No model exists with that ID.")
    return render_template("delete_model.html", model=model)


@app.post("/models/<int:model_id>/delete")
def delete_model_form(model_id):
    with connect_db() as connection:
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM Models WHERE model_id = %s", (model_id,))
            deleted = cursor.rowcount
    if not deleted:
        return respond_error(404, "model_not_found", "No model exists with that ID.")
    return redirect(url_for("models_page", notice="deleted"), code=303)


@app.get("/scripts")
def scripts_page():
    try:
        scripts = gitlab_client.list_scripts()
        error = None
    except gitlab_client.GitLabError as exc:
        scripts = []
        error = str(exc)
    return render_template("scripts.html", scripts=scripts, error=error,
                           path=request.args.get("path", ""), commit=request.args.get("commit", ""))


@app.post("/scripts")
def create_script_form():
    mode = request.form.get("mode")
    script_text = ""
    if mode == "upload":
        uploaded = request.files.get("file")
        filename = uploaded.filename if uploaded else ""
        content = uploaded.stream.read(1024 * 1024 + 1) if uploaded else b""
    elif mode == "create":
        filename = request.form.get("filename", "")
        script_text = request.form.get("content", "")
        content = script_text.encode("utf-8")
    else:
        return respond_error(400, "validation_error", "Choose whether to upload or create a script.")
    try:
        path, commit = gitlab_client.create_script(filename, content)
    except (ValueError, gitlab_client.GitLabError) as exc:
        status = 400 if isinstance(exc, ValueError) else 503
        if status == 503:
            app.logger.warning("GitLab request failed: %s", exc)
        return render_template("scripts.html", scripts=[], error=str(exc), path="", commit="",
                               filename=filename if mode == "create" else "", content=script_text), status
    return redirect(url_for("scripts_page", path=path, commit=commit), code=303)


def client_auth_error():
    if not request.is_secure:
        return error_response(403, "https_required", "HTTPS is required for client credentials.")
    expected = os.environ.get("CLIENT_PRE_SHARED_KEY", "")
    if len(expected.encode("utf-8")) < 32:
        return error_response(503, "client_auth_not_configured", "Configure a client pre-shared key of at least 32 bytes.")
    supplied = request.headers.get("X-Client-Key", "")
    if not hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8")):
        return error_response(401, "unauthorized", "Client authentication failed.")
    return None


@app.get("/api/client/tests")
def client_tests():
    error = client_auth_error()
    if error is not None:
        return error
    tests = []
    for test in fetch_test_definitions(enabled_only=True):
        targets = test_targets(test)
        if targets:
            tests.append({
                "test_id": test["test_id"], "name": test["name"], "image_version": test["image_version"],
                "models": [{"laptop_model": target["laptop_model"], "revision": target["revision"]} for target in targets],
            })
    return jsonify(tests=tests)


@app.get("/api/client/tests/<int:test_id>/tickets")
def client_test_tickets(test_id):
    error = client_auth_error()
    if error is not None:
        return error
    image = request.args.get("image_version", "")
    model = request.args.get("laptop_model", "")
    revision = request.args.get("revision", "")
    if not image or len(image) > 255 or not model or len(model) > 255 or not re.fullmatch(r"[a-f0-9]{64}", revision):
        return error_response(400, "validation_error", "Provide image_version, laptop_model, and the revision returned by discovery.")
    tests = fetch_test_definitions(test_id, enabled_only=True)
    if not tests or tests[0]["image_version"] != image:
        return error_response(404, "test_not_available", "No published test matches that ID and image version.")
    for target in test_targets(tests[0]):
        if target["laptop_model"] == model:
            if target["revision"] != revision:
                return error_response(409, "test_changed", "The test changed. Poll for the current revision before retrying.")
            return jsonify(test_id=test_id, name=tests[0]["name"], image_version=image,
                           laptop_model=model, revision=revision, tickets=target["tickets"])
    return error_response(404, "test_not_available", "No published test matches that laptop model.")


@app.post("/api/client/checkout")
def client_checkout():
    error = client_auth_error()
    if error is not None:
        return error
    if not request.is_json:
        return error_response(415, "unsupported_media_type", "Send a JSON object with Content-Type: application/json.")
    try:
        data = request.get_json()
    except BadRequest:
        return error_response(400, "invalid_json", "The request body is not valid JSON.")
    if not isinstance(data, dict):
        return error_response(400, "invalid_json", "The JSON body must be an object.")
    image = data.get("image_version")
    revision = data.get("commit_hash")
    if revision == "":
        revision = None
    if not isinstance(image, str) or not image.strip() or len(image.strip()) > 255:
        return error_response(400, "validation_error", "image_version is required and must be at most 255 characters.")
    if revision is not None and (not isinstance(revision, str) or not re.fullmatch(r"[a-fA-F0-9]{40}", revision)):
        return error_response(400, "validation_error", "commit_hash must be a full 40-character commit hash.")
    info = gitlab_client.checkout_info(revision)
    info["image_version"] = image.strip()
    return jsonify(info)


def test_json_input():
    if not request.is_json:
        return None, error_response(415, "unsupported_media_type", "Send a JSON object with Content-Type: application/json.")
    try:
        data = request.get_json()
    except BadRequest:
        return None, error_response(400, "invalid_json", "The request body is not valid JSON.")
    if not isinstance(data, dict):
        return None, error_response(400, "invalid_json", "The JSON body must be an object.")
    test, errors = validate_test(data)
    if errors:
        return None, error_response(400, "validation_error", "Correct the indicated fields.", errors)
    return test, None


@app.get("/api/tests")
def list_tests_api():
    return jsonify(tests=fetch_test_definitions())


@app.get("/api/tests/<int:test_id>")
def get_test_api(test_id):
    tests = fetch_test_definitions(test_id)
    if not tests:
        return error_response(404, "test_not_found", "No test exists with that ID.")
    return jsonify(test=tests[0])


@app.post("/api/tests")
def create_test_api():
    data, error = test_json_input()
    if error is not None:
        return error
    test_id = save_test(data)
    tests = fetch_test_definitions(test_id)
    if not tests:
        return error_response(409, "test_changed", "The test was removed immediately after saving.")
    return jsonify(test=tests[0]), 201, {"Location": f"/api/tests/{test_id}"}


@app.put("/api/tests/<int:test_id>")
def update_test_api(test_id):
    data, error = test_json_input()
    if error is not None:
        return error
    if save_test(data, test_id) is None:
        return error_response(404, "test_not_found", "No test exists with that ID.")
    tests = fetch_test_definitions(test_id)
    if not tests:
        return error_response(409, "test_changed", "The test was removed immediately after saving.")
    return jsonify(test=tests[0])


@app.delete("/api/tests/<int:test_id>")
def delete_test_api(test_id):
    if not remove_test(test_id):
        return error_response(404, "test_not_found", "No test exists with that ID.")
    return jsonify(message="Test deleted.")


@app.get("/api/models")
def list_models():
    return jsonify(models=fetch_models())


@app.put("/api/models/<int:model_id>")
def update_model_api(model_id):
    is_htmx = request.headers.get("HX-Request") == "true" and not request.is_json
    if is_htmx:
        name = request.form.get("name", "")
    elif request.is_json:
        data = request.get_json()
        if not isinstance(data, dict) or set(data) != {"name"}:
            return error_response(400, "validation_error", "Provide a JSON object containing only name.")
        name = data["name"]
    else:
        return error_response(415, "unsupported_media_type", "Send a JSON object with Content-Type: application/json.")
    error = validate_model_name(name)
    code = 400
    if not error:
        try:
            with connect_db() as connection:
                with connection.cursor() as cursor:
                    cursor.execute("UPDATE Models SET name = %s WHERE model_id = %s", (name.strip(), model_id))
                    cursor.execute("SELECT model_id, name FROM Models WHERE model_id = %s", (model_id,))
                    model = cursor.fetchone()
        except pymysql.err.IntegrityError as exc:
            if not exc.args or exc.args[0] != 1062:
                raise
            error = "A model with that name already exists."
            code = 409
        else:
            if model is None:
                return respond_error(404, "model_not_found", "No model exists with that ID.")
            if is_htmx:
                return render_template("_model_row.html", model=model, value=model["name"], row_error=None, saved=True)
            return jsonify(model=model)
    if is_htmx:
        model = fetch_model(model_id)
        if model is None:
            return respond_error(404, "model_not_found", "No model exists with that ID.")
        return render_template("_model_row.html", model=model, value=name, row_error=error, saved=False), code
    return error_response(code, "validation_error" if code == 400 else "duplicate_model", error, {"name": error})


@app.get("/api/tickets")
def list_tickets():
    return jsonify(tickets=fetch_tickets())


@app.get("/api/tickets/<int:ticket_id>")
def get_ticket(ticket_id):
    ticket = fetch_ticket(ticket_id)
    if ticket is None:
        return error_response(404, "ticket_not_found", "No ticket exists with that ID.")
    return jsonify(ticket=ticket)


@app.post("/api/tickets")
def create_ticket():
    data, error = ticket_input()
    if error is not None:
        return error
    ticket = insert_ticket(data)
    ticket_id = ticket["ticket_id"]
    return jsonify(ticket=ticket), 201, {"Location": f"/api/tickets/{ticket_id}"}


@app.put("/api/tickets/<int:ticket_id>")
def update_ticket(ticket_id):
    if request.headers.get("HX-Request") == "true" and not request.is_json:
        ticket = fetch_ticket(ticket_id)
        if ticket is None:
            return respond_error(404, "ticket_not_found", "No ticket exists with that ID.")
        draft, errors = ticket_form_draft()
        if not errors and request.form.get("rendered_type") != draft["type"]:
            draft["payload"] = ""
            errors["type"] = "Type changed. Enter the new instructions or script and save again."
            return render_ticket_row(ticket, draft, errors)
        if not errors:
            data, errors = validate_ticket(draft)
        if not errors:
            try:
                saved = save_ticket(ticket_id, data)
            except UnknownModelError as exc:
                errors["laptop_models"] = str(exc)
            else:
                if saved is None:
                    return respond_error(404, "ticket_not_found", "No ticket exists with that ID.")
                return render_ticket_row(saved, saved, {}, saved=True)
        return render_ticket_row(ticket, draft, errors, status=400)
    data, error = ticket_input()
    if error is not None:
        return error
    ticket = save_ticket(ticket_id, data)
    if ticket is None:
        return error_response(404, "ticket_not_found", "No ticket exists with that ID.")
    return jsonify(ticket=ticket)


@app.delete("/api/tickets/<int:ticket_id>")
def delete_ticket(ticket_id):
    deleted = remove_ticket(ticket_id)
    if not deleted:
        return error_response(404, "ticket_not_found", "No ticket exists with that ID.")
    return jsonify(message="Ticket deleted.")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    app.run(host="127.0.0.1", port=8000)
