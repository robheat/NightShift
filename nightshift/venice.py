"""Minimal Venice API client (standard library only).

Endpoints used (docs.venice.ai, read Dec 17, 2026):
  GET  /billing/balance        remaining DIEM this epoch, consumption currency
  GET  /api_keys/rate_limits   nextEpochBegins (reset time)
  GET  /models                 per-model price per 1M tokens, in DIEM and USD
  POST /chat/completions       the only call that spends anything
"""

import json
import urllib.error
import urllib.request

DEFAULT_BASE_URL = "https://api.venice.ai/api/v1"


class VeniceError(Exception):
    def __init__(self, status, message, code=None):
        super().__init__(f"Venice API error {status}: {message}")
        self.status = status
        self.code = code
        self.message = message

    @property
    def insufficient_balance(self):
        return self.status == 402

    @property
    def transient(self):
        return self.status in (429, 500, 502, 503, 504) or self.status is None


def urllib_transport(method, url, headers, body, timeout):
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw) if raw else {}
        except ValueError:
            payload = {"error": raw[:500]}
        return err.code, payload
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        raise VeniceError(None, f"could not reach Venice ({err})")


class VeniceClient:
    def __init__(self, api_key, base_url=DEFAULT_BASE_URL, transport=None, timeout=300):
        if not api_key:
            raise ValueError("VENICE_API_KEY is not set")
        self._key = api_key
        self.base_url = base_url.rstrip("/")
        self.transport = transport or urllib_transport
        self.timeout = timeout
        self.chat_calls = 0

    def __repr__(self):  # never show the key
        return f"VeniceClient(base_url={self.base_url!r})"

    def _call(self, method, path, body=None, timeout=60):
        headers = {
            "Authorization": f"Bearer {self._key}",
            "Accept": "application/json",
            "User-Agent": "night-shift/0.1",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        status, payload = self.transport(method, self.base_url + path, headers, body, timeout)
        if status >= 400:
            msg = payload.get("error") if isinstance(payload, dict) else payload
            code = None
            if isinstance(msg, dict):
                code = msg.get("code")
                msg = msg.get("message") or json.dumps(msg)
            if isinstance(payload, dict) and not code:
                code = payload.get("code")
            raise VeniceError(status, str(msg)[:500], code)
        return payload

    def balance(self):
        return self._call("GET", "/billing/balance")

    def rate_limits(self):
        return self._call("GET", "/api_keys/rate_limits")

    def models(self):
        return self._call("GET", "/models?type=text")

    def chat(self, model, messages, max_completion_tokens, temperature=0.6):
        body = {
            "model": model,
            "messages": messages,
            "max_completion_tokens": max_completion_tokens,
            "temperature": temperature,
            "stream": False,
            "venice_parameters": {
                "include_venice_system_prompt": False,
                "enable_web_search": "off",
            },
        }
        self.chat_calls += 1
        return self._call("POST", "/chat/completions", body, timeout=self.timeout)
