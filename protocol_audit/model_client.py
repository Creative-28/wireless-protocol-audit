"""Chat Completions function calling for the model-assisted teaching workflow."""

import json
import os
from dataclasses import dataclass, field
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

DEFAULT_BASE_URL = "https://api.openai.com/v1"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


class ModelError(RuntimeError):
    """The model configuration, request, or tool response was unusable."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True)
class ModelClient:
    base_url: str
    model: str
    api_key: str = field(default="", repr=False)

    @classmethod
    def from_env(cls) -> "ModelClient":
        base_url = (os.getenv("OPENAI_BASE_URL", "").strip() or DEFAULT_BASE_URL).rstrip("/")
        model = os.getenv("OPENAI_MODEL", "").strip()
        key = os.getenv("OPENAI_API_KEY", "").strip()
        url = urlsplit(base_url)
        if (not url.hostname or url.username or url.password or url.query or url.fragment
                or url.scheme not in ("https", "http")):
            raise ModelError("Set OPENAI_BASE_URL to the provider's API base URL.")
        if url.scheme == "http" and url.hostname not in LOOPBACK:
            raise ModelError("Use HTTPS for a remote model endpoint.")
        if not model:
            raise ModelError("Set OPENAI_MODEL to a tool-calling model from your provider.")
        if not key and url.hostname not in LOOPBACK:
            raise ModelError("Set OPENAI_API_KEY for the remote model endpoint.")
        return cls(base_url, model, key)

    def call_tool(self, instructions: str, context: dict, name: str, properties: dict) -> dict:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": instructions},
                {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
            ],
            "tools": [{
                "type": "function",
                "function": {
                    "name": name,
                    "parameters": {
                        "type": "object",
                        "properties": properties,
                        "required": list(properties),
                        "additionalProperties": False,
                    },
                },
            }],
            "tool_choice": {"type": "function", "function": {"name": name}},
        }
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        request = Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        response = self.send(request)
        try:
            calls = response["choices"][0]["message"]["tool_calls"]
            if len(calls) != 1 or calls[0]["type"] != "function":
                raise ValueError
            function = calls[0]["function"]
            arguments = json.loads(function["arguments"])
            if function["name"] != name or not isinstance(arguments, dict):
                raise ValueError
        except (IndexError, KeyError, TypeError, ValueError) as error:
            raise ModelError(f"The configured model did not return one {name} tool call.") from error

        if arguments.keys() != properties.keys():
            raise ModelError(f"The {name} arguments do not match the schema.")
        for key, prop in properties.items():
            value = arguments[key]
            if not isinstance(value, str) or ("enum" in prop and value not in prop["enum"]):
                raise ModelError(f"The {name}.{key} argument is outside the allowed values.")
            if len(value) > 600:
                raise ModelError(f"The {name}.{key} argument is too long.")
        return arguments

    def send(self, request: Request) -> dict:
        try:
            with build_opener(NoRedirect()).open(request, timeout=45) as response:
                return json.load(response)
        except HTTPError as error:
            error.close()
            raise ModelError(f"Model endpoint returned HTTP {error.code}. Check model and API access.") from error
        except (URLError, TimeoutError, OSError) as error:
            raise ModelError("Could not connect to the model endpoint.") from error
        except (UnicodeError, ValueError) as error:
            raise ModelError("Model endpoint returned invalid JSON.") from error
