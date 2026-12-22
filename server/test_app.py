import io
import os
import unittest
from unittest.mock import MagicMock, patch

import pymysql
from werkzeug.datastructures import MultiDict

from app import app, UnknownModelError, test_targets
import gitlab_client


class TicketApiTests(unittest.TestCase):
    def setUp(self):
        app.config["TESTING"] = True
        self.client = app.test_client()

    def test_validation_reports_all_invalid_fields(self):
        response = self.client.post("/api/tickets", json={
            "type": "auto",
            "payload": "test.txt",
            "laptop_model": " ",
            "title": "Test", "extra": True,
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(response.json["error"]["details"]), {"payload", "laptop_models", "unknown_fields"})

    def test_invalid_json_and_media_type_return_json_errors(self):
        malformed = self.client.post("/api/tickets", data="{", content_type="application/json")
        wrong_type = self.client.post("/api/tickets", data="{}", content_type="text/plain")
        self.assertEqual((malformed.status_code, malformed.json["error"]["code"]), (400, "invalid_json"))
        self.assertEqual((wrong_type.status_code, wrong_type.json["error"]["code"]), (415, "unsupported_media_type"))

    def test_rejects_cross_origin_writes(self):
        response = self.client.post("/api/tickets", json={}, headers={"Origin": "https://example.com"})
        self.assertEqual((response.status_code, response.json["error"]["code"]), (403, "invalid_origin"))

    def test_update_does_not_confuse_unchanged_with_missing(self):
        connection = MagicMock()
        cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.rowcount = 0
        cursor.fetchone.side_effect = [
            {"ticket_id": 7},
            {"ticket_id": 7, "title": "Test", "type": "manual", "payload": "test", "comments": None, "all_models": 1},
        ]
        cursor.fetchall.return_value = []
        with patch("app.connect_db", return_value=connection):
            response = self.client.put("/api/tickets/7", json={"title": "Test", "type": "manual", "payload": "test", "all_models": True})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["ticket"]["ticket_id"], 7)

    def test_ticket_with_reports_returns_conflict(self):
        with patch("app.connect_db", side_effect=pymysql.err.IntegrityError(1451, "foreign key")):
            response = self.client.delete("/api/tickets/7")
        self.assertEqual((response.status_code, response.json["error"]["code"]), (409, "ticket_in_use"))

    def test_api_rejects_unknown_model(self):
        with patch("app.insert_ticket", side_effect=UnknownModelError("Select existing laptop models.")):
            response = self.client.post("/api/tickets", json={
                "title": "Test", "type": "manual", "payload": "test", "laptop_model": "unknown"
            })
        self.assertEqual(response.status_code, 400)
        self.assertIn("laptop_models", response.json["error"]["details"])

    def test_http_errors_are_json(self):
        response = self.client.get("/api/not-a-route")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json["error"]["code"], "not_found")

    def test_untrusted_host_returns_stable_error_without_template_rendering(self):
        response = self.client.get("/", base_url="https://untrusted.example")
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"not trusted", response.data)


class TestSchedulingTests(unittest.TestCase):
    def setUp(self):
        app.config["TESTING"] = True
        self.client = app.test_client()
        self.headers = {"X-Client-Key": "x" * 32}
        self.plan = {
            "test_id": 5, "name": "Smoke", "image_version": "Build 1", "enabled": True, "generation": 1,
            "tickets": [
                {"ticket_id": 1, "title": "Shared", "type": "manual", "payload": "Check", "comments": None,
                 "all_models": True, "laptop_models": ["Model A", "Model B"]},
                {"ticket_id": 2, "title": "A only", "type": "auto", "payload": "scripts/a.ps1", "comments": None,
                 "all_models": False, "laptop_models": ["Model A"]},
            ],
        }

    @patch.dict(os.environ, {"CLIENT_PRE_SHARED_KEY": "x" * 32})
    @patch("app.fetch_test_definitions")
    def test_discovery_and_model_image_revision_filter(self, fetch):
        fetch.return_value = [self.plan]
        response = self.client.get("/api/client/tests", base_url="https://localhost", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        test = response.json["tests"][0]
        self.assertEqual(test["image_version"], "Build 1")
        self.assertEqual([model["laptop_model"] for model in test["models"]], ["Model A", "Model B"])
        revision = test["models"][1]["revision"]
        response = self.client.get("/api/client/tests/5/tickets", base_url="https://localhost", headers=self.headers,
                                   query_string={"image_version": "Build 1", "laptop_model": "Model B", "revision": revision})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([ticket["ticket_id"] for ticket in response.json["tickets"]], [1])
        self.assertEqual(response.json["tickets"][0]["type"], "manual")
        response = self.client.get("/api/client/tests/5/tickets", base_url="https://localhost", headers=self.headers,
                                   query_string={"image_version": "other", "laptop_model": "Model B", "revision": revision})
        self.assertEqual(response.status_code, 404)
        response = self.client.get("/api/client/tests/5/tickets", base_url="https://localhost", headers=self.headers,
                                   query_string={"image_version": "Build 1", "laptop_model": "Model B", "revision": "0" * 64})
        self.assertEqual((response.status_code, response.json["error"]["code"]), (409, "test_changed"))

    @patch.dict(os.environ, {"CLIENT_PRE_SHARED_KEY": "x" * 32})
    @patch("app.fetch_test_definitions")
    def test_discovery_requires_tls_and_key_and_omits_empty_targets(self, fetch):
        fetch.return_value = [{**self.plan, "tickets": []}]
        self.assertEqual(self.client.get("/api/client/tests", headers=self.headers).status_code, 403)
        self.assertEqual(self.client.get("/api/client/tests", base_url="https://localhost").status_code, 401)
        response = self.client.get("/api/client/tests", base_url="https://localhost", headers=self.headers)
        self.assertEqual(response.json["tests"], [])
        self.assertEqual(self.client.get("/api/client/tests/5/tickets", base_url="https://localhost", headers=self.headers).status_code, 400)

    def test_revision_tracks_republish_and_model_specific_ticket_changes(self):
        original = {target["laptop_model"]: target["revision"] for target in test_targets(self.plan)}
        changed = {**self.plan, "tickets": [self.plan["tickets"][0], {**self.plan["tickets"][1], "payload": "scripts/new.ps1"}]}
        revised = {target["laptop_model"]: target["revision"] for target in test_targets(changed)}
        self.assertNotEqual(original["Model A"], revised["Model A"])
        self.assertEqual(original["Model B"], revised["Model B"])
        rerun = {target["laptop_model"]: target["revision"] for target in test_targets({**self.plan, "generation": 2})}
        self.assertNotEqual(original["Model B"], rerun["Model B"])

    @patch("app.save_test")
    def test_test_api_rejects_empty_or_invalid_tickets(self, save):
        for ticket_ids in ([], [True], [0], ["1"]):
            response = self.client.post("/api/tests", json={"name": "Smoke", "image_version": "Build 1", "ticket_ids": ticket_ids})
            self.assertEqual(response.status_code, 400)
            self.assertIn("ticket_ids", response.json["error"]["details"])
        save.assert_not_called()

    @patch("app.fetch_tickets", return_value=[])
    def test_create_form_preserves_fields_on_validation_error(self, tickets):
        response = self.client.post("/tests", headers={"Origin": "http://localhost"},
                                    data={"name": "Smoke", "image_version": "Build 1"})
        self.assertEqual(response.status_code, 400)
        self.assertIn(b'value="Smoke"', response.data)
        self.assertIn(b"Select at least one valid ticket.", response.data)


class DashboardAndInlineTests(unittest.TestCase):
    def setUp(self):
        app.config["TESTING"] = True
        self.client = app.test_client()
        self.headers = {"HX-Request": "true", "Origin": "http://localhost"}
        self.ticket = {
            "ticket_id": 7, "date_time": 1700000000, "title": "Original",
            "type": "manual", "payload": "Steps", "comments": None,
            "all_models": False, "laptop_models": ["Model A"],
        }

    @patch("app.fetch_results")
    def test_dashboard_passes_combined_checkbox_filters_and_escapes_results(self, fetch):
        fetch.return_value = (["Image 1", "Image 2"], ["Model A"], [{
            "image_version": "Image 1", "laptop_model": "Model A", "title": "<example>",
            "status": "PASS", "executed_at": 1700000000, "executed_by": "Tester",
            "report_id": 2, "ticket_id": 7, "duration_sec": 0, "exit_code": 0,
            "device_serial": None, "comments": None,
        }])
        response = self.client.get("/results?image_version=Image+1&image_version=Image+2&laptop_model=Model+A&status=PASS&title_order=desc")
        self.assertEqual(response.status_code, 200)
        fetch.assert_called_once_with(["Image 1", "Image 2"], ["Model A"], ["PASS"], "desc")
        self.assertIn(b'&lt;example&gt;', response.data)
        self.assertIn(b'value="Image 1" checked', response.data)
        self.assertIn(b'value="desc" checked', response.data)
        self.assertNotIn(b"<select", response.data)

    @patch("app.fetch_results")
    def test_dashboard_empty_and_invalid_status(self, fetch):
        fetch.return_value = ([], [], [])
        self.assertIn(b"No results match", self.client.get("/results").data)
        self.assertEqual(self.client.get("/results?status=ERROR").status_code, 400)
        fetch.assert_called_once_with([], [], [], "asc")

    @patch("app.fetch_models", return_value=[{"model_id": 1, "name": "Model A"}])
    @patch("app.save_ticket")
    @patch("app.fetch_ticket")
    def test_htmx_ticket_update_returns_row_and_preserves_json_api(self, fetch, save, models):
        fetch.return_value = self.ticket
        save.return_value = {**self.ticket, "title": "Changed"}
        response = self.client.put("/api/tickets/7", headers=self.headers, data={
            "title": "Changed", "type": "manual", "rendered_type": "manual",
            "payload": "Steps", "laptop_models": "model:Model A",
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'<tr id="row-ticket-7">', response.data)
        self.assertIn(b'Saved.', response.data)
        self.assertEqual(save.call_args.args[1]["title"], "Changed")
        response = self.client.put("/api/tickets/7", json={
            "title": "Changed", "type": "manual", "payload": "Steps", "laptop_model": "Model A",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["ticket"]["title"], "Changed")

    @patch("app.fetch_models", return_value=[{"model_id": 1, "name": "Model A"}])
    @patch("app.save_ticket")
    @patch("app.fetch_ticket")
    def test_htmx_rejects_multiple_types_without_writing(self, fetch, save, models):
        fetch.return_value = self.ticket
        response = self.client.put("/api/tickets/7", headers=self.headers, data=MultiDict([
            ("title", "Changed"), ("type", "manual"), ("type", "auto"),
            ("rendered_type", "manual"), ("payload", "Steps"), ("laptop_models", "model:Model A"),
        ]))
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"Select exactly one ticket type", response.data)
        self.assertIn(b'value="Changed"', response.data)
        save.assert_not_called()

    @patch("app.fetch_model", return_value={"model_id": 1, "name": "Model A"})
    def test_htmx_model_validation_returns_row(self, fetch):
        response = self.client.put("/api/models/1", headers=self.headers, data={"name": " "})
        self.assertEqual(response.status_code, 400)
        self.assertIn(b'<tr id="row-model-1">', response.data)
        self.assertIn(b"Enter a laptop model name.", response.data)


class TicketFormTests(unittest.TestCase):
    def setUp(self):
        app.config["TESTING"] = True
        self.client = app.test_client()
        self.ticket = {
            "ticket_id": 7, "date_time": 1700000000, "title": "Display test", "type": "manual",
            "payload": "Check display", "comments": None, "laptop_models": ["Model A"], "all_models": False,
        }
        self.origin = {"Origin": "http://localhost"}
        self.models = [
            {"model_id": 1, "name": "Model A"},
            {"model_id": 2, "name": "Model B"},
        ]
        patcher = patch("app.fetch_models", return_value=self.models)
        patcher.start()
        self.addCleanup(patcher.stop)

    @patch("app.fetch_tickets")
    def test_page_uses_local_htmx_and_escapes_values(self, fetch):
        fetch.return_value = [{**self.ticket, "payload": "<script>alert(1)</script>"}]
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'<script src="/static/htmx.min.js" defer></script>', response.data)
        self.assertIn(b"&lt;script&gt;", response.data)
        self.assertIn(b'name="payload"', response.data)
        self.assertIn(b'2023-11-14 22:13:20 UTC', response.data)
        self.assertIn(b'hx-put="/api/tickets/7"', response.data)
        self.assertIn(b'name="laptop_models" value="model:Model A" checked', response.data)
        self.assertIn(b'<select form="ticket-7" name="type"', response.data)
        self.assertIn("script-src 'self'", response.headers["Content-Security-Policy"])

    @patch("app.fetch_tickets")
    def test_filter_matches_values(self, fetch):
        fetch.return_value = [self.ticket, {**self.ticket, "ticket_id": 8, "laptop_models": ["Model B"]}]
        response = self.client.get("/?q=model+b")
        self.assertIn(b'Model B', response.data)
        self.assertNotIn(b'form="ticket-7"', response.data)

    @patch("app.fetch_tickets")
    def test_validation_preserves_new_row_and_shows_field_error(self, fetch):
        fetch.return_value = [self.ticket]
        response = self.client.post("/tickets", headers=self.origin, data={
            "title": "Test", "rendered_type": "auto", "type": "auto", "payload": "wrong.txt", "laptop_models": ["model:Model B"]
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn(b'wrong.txt', response.data)
        self.assertIn(b'Automated tickets require', response.data)

    @patch("app.save_ticket")
    def test_edit_saves_and_redirects(self, save):
        save.return_value = self.ticket
        response = self.client.post("/tickets/7", headers=self.origin, data={
            "title": "Test", "rendered_type": "manual", "type": "manual", "payload": "Changed", "laptop_models": ["model:Model A", "model:Model B"]
        })
        self.assertEqual(response.status_code, 303)
        save.assert_called_once_with(7, {"title": "Test", "type": "manual", "payload": "Changed", "comments": None, "laptop_models": ["Model A", "Model B"], "all_models": False})

    @patch("app.fetch_ticket")
    @patch("app.fetch_tickets")
    def test_edit_validation_keeps_the_edited_row_visible(self, fetch_all, fetch_one):
        fetch_all.return_value = [self.ticket]
        fetch_one.return_value = self.ticket
        response = self.client.post("/tickets/7?q=no-match", headers=self.origin, data={
            "title": "Test", "rendered_type": "auto", "type": "auto", "payload": "not-a-script", "laptop_models": ["model:Model A"]
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn(b'not-a-script', response.data)
        self.assertIn(b'Automated tickets require', response.data)
        self.assertIn(b'ticket-7', response.data)

    @patch("app.insert_ticket")
    def test_create_saves_and_redirects(self, insert):
        response = self.client.post("/tickets", headers=self.origin, data={
            "title": "Test", "rendered_type": "auto", "type": "auto", "payload": "test.ps1", "laptop_models": ["model:Model A"]
        })
        self.assertEqual(response.status_code, 303)
        insert.assert_called_once_with({"title": "Test", "type": "auto", "payload": "test.ps1", "comments": None, "laptop_models": ["Model A"], "all_models": False})

    @patch("app.remove_ticket")
    @patch("app.fetch_ticket")
    def test_delete_requires_confirmation_and_shows_conflict(self, fetch, remove):
        fetch.return_value = self.ticket
        response = self.client.get("/tickets/7/delete")
        self.assertIn(b"Delete ticket #7?", response.data)
        remove.assert_not_called()
        remove.side_effect = pymysql.err.IntegrityError(1451, "foreign key")
        response = self.client.post("/tickets/7/delete", headers=self.origin)
        self.assertEqual(response.status_code, 409)
        self.assertIn(b"cannot be deleted", response.data)

    @patch("app.insert_ticket")
    def test_form_writes_require_same_origin(self, insert):
        payload = {"title": "Test", "rendered_type": "manual", "type": "manual", "payload": "test", "laptop_models": ["model:Model A"]}
        self.assertEqual(self.client.post("/tickets", data=payload).status_code, 403)
        self.assertEqual(self.client.post("/tickets", data=payload, headers={"Origin": "https://example.com"}).status_code, 403)
        insert.assert_not_called()

    @patch("app.fetch_tickets")
    def test_database_failure_renders_an_html_error(self, fetch):
        fetch.side_effect = pymysql.err.OperationalError(2003, "connection failed")
        response = self.client.get("/")
        self.assertEqual(response.status_code, 503)
        self.assertIn(b"database request failed", response.data.lower())
        self.assertTrue(response.content_type.startswith("text/html"))

    @patch("app.insert_ticket", side_effect=UnknownModelError("Select existing laptop models."))
    @patch("app.fetch_tickets", return_value=[])
    def test_unknown_model_preserves_form_with_error(self, fetch, insert):
        response = self.client.post("/tickets", headers=self.origin, data={
            "title": "Test", "rendered_type": "manual", "type": "manual", "payload": "Keep these instructions", "laptop_models": ["model:unknown"]
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"Select existing laptop models.", response.data)
        self.assertIn(b"Keep these instructions", response.data)

    def test_model_page_and_checkboxes_use_database_values(self):
        with patch("app.fetch_tickets", return_value=[]):
            page = self.client.get("/")
        self.assertIn(b'name="laptop_models" value="model:Model B"', page.data)
        response = self.client.get("/models")
        self.assertIn(b'Model A', response.data)
        self.assertIn(b'Model B', response.data)
        self.assertIn(b'hx-put="/api/models/1"', response.data)

    def test_model_creation_and_duplicate_error(self):
        connection = MagicMock()
        cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value
        with patch("app.connect_db", return_value=connection):
            response = self.client.post("/models", headers=self.origin, data={"name": " Model C "})
            self.assertEqual(response.status_code, 303)
            cursor.execute.assert_called_once_with("INSERT INTO Models (name) VALUES (%s)", ("Model C",))
            cursor.execute.side_effect = pymysql.err.IntegrityError(1062, "duplicate")
            response = self.client.post("/models", headers=self.origin, data={"name": "Model A"})
        self.assertEqual(response.status_code, 409)
        self.assertIn(b"already exists", response.data)

    def test_model_in_use_cannot_be_deleted(self):
        connection = MagicMock()
        cursor = connection.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.execute.side_effect = pymysql.err.IntegrityError(1451, "foreign key")
        with patch("app.connect_db", return_value=connection):
            response = self.client.post("/models/1/delete", headers=self.origin)
        self.assertEqual(response.status_code, 409)
        self.assertIn(b"used by tickets", response.data)

    @patch("app.insert_ticket")
    def test_all_models_option_applies_to_future_models(self, insert):
        response = self.client.post("/tickets", headers=self.origin, data={
            "title": "Global", "type": "manual", "rendered_type": "manual",
            "payload": "Test", "laptop_models": ["__all__", "model:Model A"],
        })
        self.assertEqual(response.status_code, 303)
        self.assertTrue(insert.call_args.args[0]["all_models"])
        self.assertEqual(insert.call_args.args[0]["laptop_models"], [])

    @patch("app.insert_ticket")
    def test_no_model_selection_is_rejected(self, insert):
        with patch("app.fetch_tickets", return_value=[]):
            response = self.client.post("/tickets", headers=self.origin, data={
                "title": "Test", "type": "manual", "rendered_type": "manual", "payload": "Steps",
            })
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"Select at least one laptop model", response.data)
        insert.assert_not_called()

    @patch("gitlab_client.list_scripts", return_value=["scripts/test.ps1"])
    @patch("app.fetch_tickets", return_value=[])
    def test_switch_type_preserves_other_fields_and_shows_script_dropdown(self, fetch, scripts):
        response = self.client.post("/tickets", headers=self.origin, data={
            "title": "New test", "type": "auto", "rendered_type": "manual",
            "payload": "Old instructions", "comments": "My notes", "laptop_models": ["model:Model A"],
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'<select form="new-ticket" name="payload"', response.data)
        self.assertIn(b'<option value="scripts/test.ps1">', response.data)
        self.assertIn(b'scripts/test.ps1', response.data)
        self.assertIn(b'My notes', response.data)
        self.assertIn(b'New test', response.data)

    @patch("gitlab_client.list_scripts", return_value=["scripts/available.ps1"])
    @patch("app.fetch_tickets")
    def test_existing_automated_ticket_keeps_unlisted_script_selected(self, fetch, scripts):
        fetch.return_value = [{**self.ticket, "type": "auto", "payload": "scripts/old.ps1"}]
        response = self.client.get("/")
        self.assertIn(b'<select form="ticket-7" name="payload"', response.data)
        self.assertIn(b'<option value="scripts/old.ps1" selected>', response.data)
        self.assertIn(b'<option value="scripts/available.ps1">', response.data)

    @patch("gitlab_client.create_script", return_value=("scripts/test.ps1", "a" * 40))
    def test_script_upload_commits_file(self, create):
        response = self.client.post("/scripts", headers=self.origin, data={
            "mode": "upload", "file": (io.BytesIO(b"Write-Output 'ok'"), "test.ps1")
        })
        self.assertEqual(response.status_code, 303)
        create.assert_called_once_with("test.ps1", b"Write-Output 'ok'")

    @patch("gitlab_client.create_script", side_effect=gitlab_client.GitLabError("GitLab is unavailable."))
    def test_script_creation_failure_keeps_text(self, create):
        response = self.client.post("/scripts", headers=self.origin, data={
            "mode": "create", "filename": "test.ps1", "content": "Write-Output 'keep this'"
        })
        self.assertEqual(response.status_code, 503)
        self.assertIn(b"keep this", response.data)
        self.assertIn(b"GitLab is unavailable", response.data)


class ClientCheckoutTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()
        self.key = "k" * 32
        self.environ = patch.dict(os.environ, {"CLIENT_PRE_SHARED_KEY": self.key})
        self.environ.start()
        self.addCleanup(self.environ.stop)

    def test_rejects_http_and_bad_key(self):
        response = self.client.post("/api/client/checkout", json={"image_version": "v1"}, headers={"X-Client-Key": self.key})
        self.assertEqual(response.status_code, 403)
        response = self.client.post("/api/client/checkout", base_url="https://localhost",
                                    json={"image_version": "v1"}, headers={"X-Client-Key": "wrong"})
        self.assertEqual(response.status_code, 401)

    @patch("gitlab_client.checkout_info", return_value={"clone_url": "https://gitlab.example/g/p.git", "commit_hash": "a" * 40, "gitlab_token": "read-only"})
    def test_checkout_defaults_to_latest_and_is_not_cacheable(self, checkout):
        response = self.client.post("/api/client/checkout", base_url="https://localhost",
                                    json={"image_version": "v1"}, headers={"X-Client-Key": self.key})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["commit_hash"], "a" * 40)
        self.assertEqual(response.json["image_version"], "v1")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        checkout.assert_called_once_with(None)

    @patch("gitlab_client.checkout_info")
    def test_invalid_commit_rejected_before_gitlab_call(self, checkout):
        response = self.client.post("/api/client/checkout", base_url="https://localhost",
                                    json={"image_version": "v1", "commit_hash": "bad"},
                                    headers={"X-Client-Key": self.key})
        self.assertEqual(response.status_code, 400)
        checkout.assert_not_called()

    @patch("gitlab_client.checkout_info", return_value={"clone_url": "https://gitlab.example/g/p.git", "commit_hash": "b" * 40, "gitlab_token": "read-only"})
    def test_requested_commit_is_forwarded(self, checkout):
        response = self.client.post("/api/client/checkout", base_url="https://localhost",
                                    json={"image_version": "v1", "commit_hash": "b" * 40},
                                    headers={"X-Client-Key": self.key})
        self.assertEqual(response.status_code, 200)
        checkout.assert_called_once_with("b" * 40)

    @patch("gitlab_client.checkout_info", return_value={"commit_hash": "a" * 40})
    def test_empty_commit_uses_latest(self, checkout):
        response = self.client.post("/api/client/checkout", base_url="https://localhost",
                                    json={"image_version": "v1", "commit_hash": ""},
                                    headers={"X-Client-Key": self.key})
        self.assertEqual(response.status_code, 200)
        checkout.assert_called_once_with(None)


class GitLabClientTests(unittest.TestCase):
    def setUp(self):
        self.environ = patch.dict(os.environ, {
            "GITLAB_URL": "https://gitlab.example",
            "GITLAB_PROJECT": "group/project",
            "GITLAB_READ_TOKEN": "read-token",
            "GITLAB_WRITE_TOKEN": "write-token",
            "GITLAB_BRANCH": "main",
            "GITLAB_SCRIPT_DIR": "scripts",
        })
        self.environ.start()
        self.addCleanup(self.environ.stop)

    @patch("gitlab_client.request_api")
    def test_tree_pagination_and_script_filtering(self, request_api):
        request_api.side_effect = [
            ([{"type": "blob", "path": "scripts/a.ps1"}, {"type": "blob", "path": "other/b.ps1"}], {"X-Next-Page": "2"}),
            ([{"type": "blob", "path": "scripts/nested/c.PS1"}], {}),
        ]
        self.assertEqual(gitlab_client.list_scripts(), ["scripts/a.ps1", "scripts/nested/c.PS1"])

    @patch("gitlab_client.request_api", return_value=({"id": "b" * 40}, {}))
    def test_script_commit_uses_repo_path_and_rejects_traversal(self, request_api):
        path, commit = gitlab_client.create_script("test.ps1", b"test")
        self.assertEqual((path, commit), ("scripts/test.ps1", "b" * 40))
        action = request_api.call_args.kwargs["data"]["actions"][0]
        self.assertEqual((action["action"], action["encoding"], action["file_path"]), ("create", "base64", path))
        with self.assertRaises(ValueError):
            gitlab_client.create_script("../test.ps1", b"test")

    @patch("gitlab_client.request_api", return_value=({"id": "c" * 40}, {}))
    def test_checkout_resolves_main_and_returns_read_token(self, request_api):
        info = gitlab_client.checkout_info(None)
        request_api.assert_called_once_with("repository/commits/main")
        self.assertEqual(info["gitlab_token"], "read-token")
        self.assertEqual(info["clone_url"], "https://gitlab.example/group/project.git")

    def test_refuses_to_expose_write_token_as_read_token(self):
        with patch.dict(os.environ, {"GITLAB_WRITE_TOKEN": "read-token"}):
            with self.assertRaises(gitlab_client.GitLabError):
                gitlab_client.checkout_info(None)


if __name__ == "__main__":
    unittest.main()
