"""
Direct HTTP client for Claude API — uses Authorization: Bearer for SAP proxy compatibility.
The standard anthropic SDK sends x-api-key, which the local proxy rejects.
"""
import os
import urllib.request
import urllib.error
import json


def call_claude(messages, system=None, max_tokens=1024):
    base_url = os.environ.get("ANTHROPIC_BASE_URL", "http://localhost:6655/anthropic/")
    auth_token = os.environ.get("ANTHROPIC_AUTH_TOKEN", "")
    model = os.environ.get("ANTHROPIC_MODEL", "anthropic--claude-sonnet-latest")

    if not base_url.endswith("/"):
        base_url += "/"

    url = base_url + "v1/messages"

    payload = {"model": model, "max_tokens": max_tokens, "messages": messages}
    if system:
        payload["system"] = system

    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "anthropic-version": "2023-06-01",
            "Authorization": f"Bearer {auth_token}",
        },
        method="POST",
    )

    with urllib.request.urlopen(req, timeout=30) as resp:
        result = json.loads(resp.read().decode("utf-8"))

    return result["content"][0]["text"]
