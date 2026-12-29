"""Minimal client for a local Ollama server, using only the standard library."""
import json
import urllib.error
import urllib.request

from django.conf import settings


class AssistantError(Exception):
    pass


def chat_json(messages, schema):
    """Send a chat request constrained to `schema` and return the decoded JSON object."""
    body = json.dumps({
        "model": settings.OLLAMA_MODEL,
        "messages": messages,
        "format": schema,
        "stream": False,
        "think": False,
        "options": {"temperature": 0},
    }).encode()
    request = urllib.request.Request(
        f"{settings.OLLAMA_URL.rstrip('/')}/api/chat", data=body, headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=settings.OLLAMA_TIMEOUT) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise AssistantError(
                f"The model “{settings.OLLAMA_MODEL}” is not installed. Run: ollama pull {settings.OLLAMA_MODEL}"
            ) from exc
        raise AssistantError(f"The AI service returned an error (HTTP {exc.code}).") from exc
    except TimeoutError as exc:
        raise AssistantError("The AI service took too long to respond. Please try again.") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise AssistantError("The AI service took too long to respond. Please try again.") from exc
        raise AssistantError("The AI service is not available. Check that Ollama is running.") from exc
    except (OSError, ValueError) as exc:
        raise AssistantError("The AI service returned an unexpected response.") from exc
    try:
        result = json.loads(payload["message"]["content"])
    except (KeyError, TypeError, ValueError) as exc:
        raise AssistantError("The AI service returned an unexpected response.") from exc
    if not isinstance(result, dict):
        raise AssistantError("The AI service returned an unexpected response.")
    return result
