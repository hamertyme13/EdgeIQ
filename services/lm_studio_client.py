"""Optional, loopback-only structured inference for Ask EdgeIQ."""

import json
import os
from urllib.parse import urlsplit

import requests


def lm_studio_model(role: str) -> str:
    return os.getenv(f"LM_STUDIO_{role.upper()}_MODEL", "").strip() or os.getenv("LM_STUDIO_MODEL", "").strip()


def lm_studio_structured(messages: list[dict], schema: dict, *, role: str, timeout: int) -> dict | None:
    model = lm_studio_model(role)
    if os.getenv("EDGEIQ_LOCAL_LLM", "").strip().lower() != "lmstudio" or not model:
        return None
    try:
        url = urlsplit(os.getenv("LM_STUDIO_BASE_URL", "http://127.0.0.1:1234/v1").strip())
        if (url.scheme != "http" or url.hostname not in {"127.0.0.1", "::1"}
                or url.username or url.password or url.query or url.fragment or url.path.rstrip("/") != "/v1"):
            return None
        with requests.Session() as session:
            session.trust_env = False
            response = session.post(
                url.geturl().rstrip("/") + "/chat/completions",
                json={"model": model, "messages": messages, "temperature": 0,
                      "max_tokens": 384 if role == "planner" else 768,
                      "response_format": {"type": "json_schema", "json_schema": {
                          "name": "edgeiq_" + role, "strict": True, "schema": schema,
                      }}},
                timeout=(1, min(timeout, 12)), allow_redirects=False,
            )
            if response.status_code != 200:
                return None
            value = json.loads(response.json()["choices"][0]["message"]["content"])
            return value if isinstance(value, dict) else None
    except (ValueError, TypeError, KeyError, IndexError, requests.RequestException):
        return None
