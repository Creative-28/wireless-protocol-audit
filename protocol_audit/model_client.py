"""Chat Completions function calling with validation for project agents."""

import json
import os
from dataclasses import dataclass, field
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

DEFAULT_BASE_URL = "https://api.openai.com/v1"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
DEFAULT_FIELD_LIMIT = 600
MAX_RESPONSE_BYTES = 1_048_576


class ModelError(RuntimeError):
    """The model configuration, request, or tool response was unusable."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # API 请求带授权头时也只发往配置的地址，禁止自动跟随重定向。
        return None


def _tool_arguments(response: dict, name: str, properties: dict) -> dict:
    """Accept exactly one complete tool call, then enforce its field constraints."""
    try:
        choice, = response["choices"]
        if choice.get("finish_reason") in ("length", "content_filter"):
            raise ModelError(f"The model stopped before completing {name} ({choice['finish_reason']}).")
        message = choice["message"]
        if message.get("refusal"):
            raise ModelError(f"The model declined the {name} request.")
        call, = message["tool_calls"]
        function = call["function"]
        if call["type"] != "function" or function["name"] != name:
            raise ValueError
        arguments = json.loads(function["arguments"])
    except (AttributeError, KeyError, TypeError, ValueError, RecursionError) as error:
        raise ModelError(f"The configured model did not return one {name} tool call.") from error

    if not isinstance(arguments, dict) or arguments.keys() != properties.keys():
        raise ModelError(f"The {name} arguments do not match the schema.")
    for key, prop in properties.items():
        value = arguments[key]
        if not isinstance(value, str) or ("enum" in prop and value not in prop["enum"]):
            raise ModelError(f"The {name}.{key} argument is outside the allowed values.")
        # 代码块可单独声明更大的上限，说明文本仍默认限制为 600 字符。
        limit = prop.get("maxLength", DEFAULT_FIELD_LIMIT)
        if len(value) > limit:
            raise ModelError(f"The {name}.{key} argument is too long (maximum {limit} characters).")
        try:
            value.encode("utf-8")
        except UnicodeEncodeError as error:
            raise ModelError(f"The {name}.{key} argument is not valid UTF-8 text.") from error
    return arguments


@dataclass(frozen=True)
class ModelClient:
    base_url: str
    model: str
    api_key: str = field(default="", repr=False)

    @classmethod
    def from_env(cls) -> "ModelClient":
        # 命令启动时读取模型名、API 地址和密钥，api_key 不出现在对象的 repr 中。
        base_url = (os.getenv("OPENAI_BASE_URL", "").strip() or DEFAULT_BASE_URL).rstrip("/")
        model = os.getenv("OPENAI_MODEL", "").strip()
        key = os.getenv("OPENAI_API_KEY", "").strip()
        try:
            url = urlsplit(base_url)
            if (not url.hostname or url.username is not None or url.query or url.fragment
                    or url.scheme not in ("https", "http") or url.port == 0
                    or not base_url.isprintable() or " " in base_url):
                raise ValueError
        except ValueError as error:
            raise ModelError("Set OPENAI_BASE_URL to the provider's API base URL.") from error
        if url.path.endswith("/chat/completions"):
            base_url = base_url.removesuffix("/chat/completions")
        # 远程地址必须使用 HTTPS 和密钥，本机回环地址允许 HTTP 及无密钥调用。
        if url.scheme == "http" and url.hostname not in LOOPBACK:
            raise ModelError("Use HTTPS for a remote model endpoint.")
        if not model:
            raise ModelError("Set OPENAI_MODEL to a tool-calling model from your provider.")
        if not key and url.hostname not in LOOPBACK:
            raise ModelError("Set OPENAI_API_KEY for the remote model endpoint.")
        if key and (not key.isascii() or not key.isprintable() or " " in key):
            raise ModelError("Check OPENAI_API_KEY for spaces or invalid characters.")
        return cls(base_url, model, key)

    def call_tool(self, instructions: str, context: dict, name: str, properties: dict) -> dict:
        # 每次请求只指定一个工具。模型通过工具参数返回结构化判断，业务流程在本地执行。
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
        return _tool_arguments(self.send(request), name, properties)

    def send(self, request: Request) -> dict:
        # 为 HTTP 调用设置超时，将服务响应、连接和 JSON 错误统一交给调用方处理。
        try:
            with build_opener(NoRedirect()).open(request, timeout=45) as response:
                body = response.read(MAX_RESPONSE_BYTES + 1)
                if len(body) > MAX_RESPONSE_BYTES:
                    raise ModelError("Model response exceeded 1 MiB.")
                return json.loads(body)
        except HTTPError as error:
            error.close()
            raise ModelError(f"Model endpoint returned HTTP {error.code}. Check model and API access.") from error
        except (URLError, TimeoutError, OSError, HTTPException) as error:
            raise ModelError("Could not connect to the model endpoint.") from error
        except (ValueError, RecursionError) as error:
            raise ModelError("Model endpoint returned invalid JSON.") from error
