"""Exercise model transport and tool validation with offline responses."""

import io
import json
import unittest
from http.client import IncompleteRead
from unittest.mock import patch

from protocol_audit.model_client import MAX_RESPONSE_BYTES, ModelClient, ModelError


def response_for(arguments):
    function = {"name": "propose_correction", "arguments": json.dumps(arguments)}
    message = {"tool_calls": [{"type": "function", "function": function}]}
    return {"choices": [{"message": message, "finish_reason": "tool_calls"}]}


class ModelClientTests(unittest.TestCase):
    def setUp(self):
        self.client = ModelClient("https://example.test/v1", "test-model")
        self.schema = {"replacement": {"type": "string", "maxLength": 4096},
                       "reason": {"type": "string"}}

    def ask(self):
        return self.client.call_tool("Edit the block", {}, "propose_correction", self.schema)

    def test_field_limits_match_schema_and_keep_default_for_explanations(self):
        valid = {"replacement": "文" * 4096, "reason": "a" * 600}
        with patch.object(ModelClient, "send", return_value=response_for(valid)) as send:
            self.assertEqual(self.ask(), valid)
            request = json.loads(send.call_args.args[0].data)
            self.assertEqual(request["tools"][0]["function"]["parameters"]["properties"], self.schema)
        for field in valid:
            with self.subTest(field=field), patch.object(
                ModelClient, "send", return_value=response_for({**valid, field: valid[field] + "x"})
            ):
                with self.assertRaisesRegex(ModelError, field + " argument is too long"):
                    self.ask()
        self.schema["replacement"]["maxLength"] = 5
        with patch.object(ModelClient, "send", return_value=response_for({"replacement": "123456", "reason": ""})):
            with self.assertRaisesRegex(ModelError, "maximum 5"):
                self.ask()

    def test_incomplete_or_ambiguous_response_never_becomes_a_patch(self):
        choice = response_for({"replacement": "ok", "reason": ""})["choices"][0]
        for body in (
            {"choices": [choice, choice]},
            {"choices": [{**choice, "finish_reason": "length"}]},
            {"choices": [{"message": {"refusal": "declined"}}]},
            {"choices": [None]},
            response_for({"replacement": "\ud800", "reason": ""}),
            response_for({"replacement": "ok"}),
        ):
            with self.subTest(body=body), patch.object(ModelClient, "send", return_value=body):
                with self.assertRaises(ModelError):
                    self.ask()

    def test_bad_config_is_reported_without_credentials(self):
        for url, key in (
            ("http://localhost:bad/v1", ""),
            ("https://[::1/v1", ""),
            ("http://example.test/v1", "dummy"),
            ("https://example.test/v1", "dummy\nbad"),
        ):
            config = {"OPENAI_BASE_URL": url, "OPENAI_API_KEY": key, "OPENAI_MODEL": "test-model"}
            with self.subTest(url=url), patch("protocol_audit.model_client.os.getenv", side_effect=config.get):
                with self.assertRaises(ModelError) as failure:
                    ModelClient.from_env()
                self.assertNotIn("dummy", str(failure.exception))

    def test_full_loopback_endpoint_avoids_duplicate_suffix(self):
        url = "http://localhost:8080/v1/chat/completions"
        config = {"OPENAI_BASE_URL": url + "/", "OPENAI_MODEL": "test-model"}
        with patch("protocol_audit.model_client.os.getenv", side_effect=config.get):
            self.client = ModelClient.from_env()
        with patch("protocol_audit.model_client.build_opener") as opener:
            body = response_for({"replacement": "ok", "reason": ""})
            opener.return_value.open.return_value = io.BytesIO(json.dumps(body).encode())
            self.assertEqual(self.ask()["replacement"], "ok")
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.full_url, url)
            self.assertNotIn("Authorization", request.headers)

    def test_missing_credential_and_loopback_configuration(self):
        config = {"OPENAI_MODEL": "test-model"}
        with patch("protocol_audit.model_client.os.getenv", side_effect=config.get):
            with self.assertRaisesRegex(ModelError, "OPENAI_API_KEY"):
                ModelClient.from_env()
            config["OPENAI_BASE_URL"] = "http://127.0.0.1:11434/v1"
            self.assertEqual(ModelClient.from_env().api_key, "")

    def test_unknown_experience_id_is_rejected(self):
        self.schema["experience_id"] = {"type": "string", "enum": ["", "known"]}
        body = response_for({"replacement": "ok", "reason": "", "experience_id": "unknown"})
        with patch.object(ModelClient, "send", return_value=body):
            with self.assertRaisesRegex(ModelError, "outside the allowed values"):
                self.ask()

    def test_transport_errors_are_model_errors(self):
        with patch("protocol_audit.model_client.build_opener") as opener:
            opener.return_value.open.side_effect = [
                io.BytesIO(b"not JSON"), io.BytesIO(b" " * (MAX_RESPONSE_BYTES + 1)), IncompleteRead(b"")
            ]
            for error in ("invalid JSON", "exceeded", "connect"):
                with self.subTest(error=error), self.assertRaisesRegex(ModelError, error):
                    self.ask()
