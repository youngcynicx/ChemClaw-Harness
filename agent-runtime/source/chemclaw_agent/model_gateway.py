"""Small provider boundary for a validated JSON tool-call adapter."""

from dataclasses import dataclass
import json
from math import isfinite
import os
from pathlib import Path
import re
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from chemclaw_v032.configs import ROOT


class GatewayError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def strict_json(data):
    def pairs(values):
        result = dict(values)
        if len(result) != len(values):
            raise ValueError("duplicate JSON property")
        return result

    def constant(_):
        raise ValueError("non-finite JSON number")

    return json.loads(data, object_pairs_hook=pairs, parse_constant=constant)


@dataclass(frozen=True)
class ModelConfig:
    base_url: str
    model: str
    api_key_env: str = "CHEMCLAW_API_KEY"
    provider: str = "openai_compatible"
    temperature: float | None = 0
    timeout: float = 35
    max_tokens: int = 1000
    retries: int = 2
    json_mode: bool = True
    token_field: str = "max_completion_tokens"

    def __post_init__(self):
        if not isinstance(self.base_url, str) or any(c.isspace() for c in self.base_url):
            raise ValueError("invalid model base_url")
        url = urlsplit(self.base_url)
        if (not url.hostname or url.username is not None or url.password is not None or url.query or url.fragment
                or not (url.scheme == "https" or url.scheme == "http" and url.hostname in {
                    "localhost", "127.0.0.1", "::1"})):
            raise ValueError("base_url requires HTTPS or local loopback HTTP")
        if not isinstance(self.model, str) or not re.fullmatch(r"[A-Za-z0-9._:/@-]{1,160}", self.model):
            raise ValueError("invalid model identifier")
        if not isinstance(self.api_key_env, str) or not re.fullmatch(r"[A-Z_][A-Z0-9_]{0,100}", self.api_key_env):
            raise ValueError("invalid API key environment variable name")
        if self.api_key_env in {"PATH", "PATHEXT", "HOME", "USERPROFILE", "SYSTEMROOT"}:
            raise ValueError("invalid API key environment variable name")
        if (type(self.timeout) not in (float, int) or not 1 <= self.timeout <= 180
                or type(self.max_tokens) is not int or not 64 <= self.max_tokens <= 8192
                or type(self.retries) is not int or not 0 <= self.retries <= 3
                or type(self.json_mode) is not bool
                or self.token_field not in ("max_tokens", "max_completion_tokens")):
            raise ValueError("invalid model request limits")
        if self.temperature is not None and (type(self.temperature) not in (int, float)
                                             or not 0 <= self.temperature <= 2):
            raise ValueError("invalid model temperature")
        if not isinstance(self.provider, str) or self.provider not in PROVIDERS:
            raise ValueError("unknown model provider")


def load_config(path=None):
    explicit = path is not None
    path = Path(path) if explicit else ROOT / "configs" / "model.local.json"
    if explicit or path.is_file():
        data = strict_json(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or set(data) - ModelConfig.__dataclass_fields__.keys():
            raise ValueError("unknown model configuration fields")
        if not {"base_url", "model"} <= data.keys():
            raise ValueError("model configuration requires base_url and model")
        return ModelConfig(**data)
    if not os.environ.get("CHEMCLAW_MODEL") or not os.environ.get("CHEMCLAW_BASE_URL"):
        raise GatewayError("model_configuration_missing")
    return ModelConfig(base_url=os.environ["CHEMCLAW_BASE_URL"], model=os.environ["CHEMCLAW_MODEL"])


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def metrics(response):
    raw = response.get("usage")
    usage = {key: raw[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens")
             if isinstance(raw, dict) and type(raw.get(key)) is int and raw[key] >= 0}
    for key in ("cost", "total_cost"):
        cost = raw.get(key) if isinstance(raw, dict) else None
        if cost is None:
            cost = response.get(key)
        if type(cost) in (int, float) and isfinite(cost) and cost >= 0:
            usage["provider_reported_cost"] = cost
            currency = (raw or {}).get("currency") if isinstance(raw, dict) else None
            currency = currency or response.get("currency")
            if isinstance(currency, str) and re.fullmatch(r"[A-Z]{3}", currency):
                usage["currency"] = currency
            break
    return usage


class OpenAICompatible:
    MAX_RESPONSE = 1_000_000

    def __init__(self, config):
        self.config = config
        self.opener = build_opener(NoRedirect())

    def complete(self, system, context, emit):
        config = self.config
        secret = os.environ.get(config.api_key_env)
        if not secret:
            raise GatewayError("model_api_key_missing")
        if not secret.isascii() or any(ord(ch) <= 32 or ord(ch) == 127 for ch in secret):
            raise GatewayError("model_api_key_invalid")
        context_json = json.dumps(context, ensure_ascii=False, allow_nan=False)
        if len(system) + len(context_json) > 36_000:
            raise GatewayError("model_context_limit_exceeded")
        body = {"model": config.model, config.token_field: config.max_tokens,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": context_json}]}
        if config.temperature is not None:
            body["temperature"] = config.temperature
        if config.json_mode:
            body["response_format"] = {"type": "json_object"}
        request = Request(config.base_url.rstrip("/") + "/chat/completions",
                          data=json.dumps(body).encode(), method="POST",
                          headers={"Authorization": "Bearer " + secret, "Content-Type": "application/json"})
        for attempt in range(1, config.retries + 2):
            started = monotonic()
            code, retryable, usage = "ok", False, {}
            try:
                with self.opener.open(request, timeout=config.timeout) as result:
                    data = result.read(self.MAX_RESPONSE + 1)
                if len(data) > self.MAX_RESPONSE:
                    raise ValueError("response too large")
                response = strict_json(data)
                usage = metrics(response)
                choice = response["choices"][0]
                if choice.get("finish_reason") in {"length", "content_filter"}:
                    raise ValueError("response incomplete")
                value = strict_json(choice["message"]["content"])
                if not isinstance(value, dict):
                    raise ValueError("expected JSON object")
                return value
            except HTTPError as exc:
                code = f"model_http_{exc.code}"
                retryable = exc.code in {408, 429, 500, 502, 503, 504}
                exc.close()
            except (URLError, TimeoutError) as exc:
                code = "model_timeout" if isinstance(getattr(exc, "reason", exc), TimeoutError) else "model_transport_error"
                retryable = True
            except (ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError):
                code = "model_invalid_output"
            finally:
                emit("model_call", provider=config.provider, model=config.model, attempt=attempt,
                     duration_ms=round((monotonic() - started) * 1000), status=code, usage=usage)
            if not retryable or attempt > config.retries:
                raise GatewayError(code)
            sleep(min(2 ** (attempt - 1), 4))

    def test(self, emit):
        value = self.complete('Connection test. Return only this JSON object: {"ok":true}', {"ping": True}, emit)
        if value != {"ok": True} or value["ok"] is not True:
            raise GatewayError("model_invalid_connection_response")


PROVIDERS = {"openai_compatible": OpenAICompatible}


def gateway(path=None):
    config = load_config(path)
    return PROVIDERS[config.provider](config)
