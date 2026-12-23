"""Jev, TypeSafe's hosted decision model, as a System One model for Flash.

Flash hands this program one request on stdin: a state and typed
questions (yes/no, choice, score). They go to TypeSafe's
POST /v1/systemone all at once, and Jev's answers come back to Flash
in Flash's own typed shape, which flash.systemone_api checks before
anything is written. An answer that is missing, or not what its
question asked for, is an error, never a guess.

`python jev.py check` says whether the key works and which models it
can use, for the /jev command.

Only Python's standard library is used, beside Flash itself.
"""

from __future__ import annotations

import json
import os
import random
import sys
import time
import urllib.error
import urllib.request
from email.utils import parsedate_to_datetime
from typing import Any

from flash.systemone_api import Model, ProtocolError, Question, serve

VERSION = "0.1.0"
BASE_URL = "https://api.typesafe.ai"
SYSTEM_ONE_PATH = "/v1/systemone"
MODELS_PATH = "/v1/models"
DEFAULT_MODEL = "jev-latest"

# Flash stops the program at the manifest's 30 seconds; this leaves
# room to say why rather than be cut off.
BUDGET_SECONDS = 26.0
TRIES = 3
RETRY_STATUSES = {408, 429, 500, 502, 503, 504}
# The longest a Retry-After is waited for.
MAX_WAIT_SECONDS = 8.0

# What each answer type carries, in Flash's shape. Jev also tags each
# answer with its "type", which Flash's shape does not have.
ANSWER_KEYS = {
    "noul": ("noul",),
    "choice": ("choice", "probabilities", "confidence"),
    "score": ("score", "probabilities", "legend", "confidence"),
}


class JevError(ProtocolError):
    """Jev could not answer, with what to do about it."""


# --- Settings ----------------------------------------------------------------


def setting(name: str, env: str = "", default: str = "") -> str:
    """The extension's setting NAME when it was changed, else environment
    variable ENV, else DEFAULT. Flash hands over a setting left as it
    was as its default, so the variable still counts then."""

    value = os.environ.get(f"FLASH_SETTING_{name.upper()}", "").strip()
    if value and value != default:
        return value
    return (os.environ.get(env, "").strip() if env else "") or default


def api_key() -> str:
    key = setting("api_key", "TYPESAFE_API_KEY")
    if not key:
        raise JevError(
            "there is no TypeSafe API key. Set one in the jev extension's "
            "settings (Extensions page, Settings on jev, API key), or in "
            "TYPESAFE_API_KEY")
    if not key.isascii() or not key.isprintable() or " " in key:
        raise JevError(
            "the TypeSafe API key has spaces or characters a key cannot "
            "have; paste it again")
    return key


def base_url() -> str:
    return setting("base_url", "TYPESAFE_BASE_URL", BASE_URL).rstrip("/")


def model_name() -> str:
    return setting("model", "TYPESAFE_DEFAULT_MODEL", DEFAULT_MODEL)


# --- The API -----------------------------------------------------------------


def _message(body: Any) -> str:
    """The reason in an error BODY, however the API put it."""

    if isinstance(body, dict):
        error, detail = body.get("error"), body.get("detail")
        if isinstance(error, str):
            return error
        if isinstance(error, dict) and isinstance(error.get("message"), str):
            return error["message"]
        if isinstance(body.get("message"), str):
            return body["message"]
        if isinstance(detail, str):
            return detail
        if isinstance(detail, dict) and isinstance(detail.get("message"), str):
            return detail["message"]
        if isinstance(detail, list):
            found = [str(d.get("msg") or d.get("message"))
                     for d in detail if isinstance(d, dict)
                     and (d.get("msg") or d.get("message"))]
            if found:
                return "; ".join(found)
    text = body if isinstance(body, str) else json.dumps(body)
    return text[:200] + ("…" if len(text) > 200 else "")


def _explain(status: int, reason: str, model: str) -> str:
    said = f" ({reason})" if reason else ""
    if status == 401:
        return (f"TypeSafe did not accept the API key{said}. Check the key "
                "in the jev extension's settings, or TYPESAFE_API_KEY")
    if status == 403:
        return (f"TypeSafe would not let this key use {model}{said}. The "
                "account may not have access to it yet")
    if status == 404:
        return (f"TypeSafe has no model called {model}, or the API address "
                f"is wrong{said}. /jev lists the models the key can use")
    if status in (400, 413, 422):
        return f"TypeSafe turned the request down{said}"
    if status == 429:
        return f"TypeSafe's rate limit was reached{said}. Try again shortly"
    if status >= 500:
        return f"TypeSafe had a problem answering ({status}){said}"
    return f"TypeSafe answered {status}{said}"


def _retry_after(headers: Any) -> float | None:
    """How long the server asked to be given, in seconds, if it said."""

    if headers is None:
        return None
    millis = headers.get("retry-after-ms")
    if millis:
        try:
            return max(0.0, float(millis) / 1000)
        except ValueError:
            pass
    value = headers.get("retry-after")
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError):
        return None


def _backoff(attempt: int) -> float:
    return min(4.0, 0.5 * 2 ** attempt) * (0.75 + random.random() / 2)


def call(method: str, path: str, body: dict | None = None,
         model: str = "", budget: float = BUDGET_SECONDS) -> Any:
    """The API's JSON answer to METHOD on PATH, trying again on a busy
    server or a dropped connection while BUDGET lasts."""

    key = api_key()
    url = base_url() + path
    data = None if body is None else json.dumps(body).encode()
    headers = {
        "Authorization": f"Bearer {key}",
        "Accept": "application/json",
        "User-Agent": f"flash-jev/{VERSION}",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    deadline = time.monotonic() + budget
    for attempt in range(TRIES):
        left = deadline - time.monotonic()
        if left <= 0.2:
            break
        if attempt:
            headers["X-TypeSafe-Retry-Count"] = str(attempt)
        request = urllib.request.Request(url, data=data, method=method,
                                         headers=headers)
        wait = _backoff(attempt)
        try:
            with urllib.request.urlopen(request, timeout=left) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raw = exc.read() or b""
            try:
                found: Any = json.loads(raw)
            except ValueError:
                found = raw.decode("utf-8", "replace")
            if exc.code not in RETRY_STATUSES or attempt == TRIES - 1:
                raise JevError(_explain(exc.code, _message(found),
                                        model)) from None
            asked = _retry_after(exc.headers)
            if asked is not None:
                if asked > MAX_WAIT_SECONDS:
                    raise JevError(_explain(exc.code, _message(found),
                                            model)) from None
                wait = asked
            if time.monotonic() + wait >= deadline:
                raise JevError(_explain(exc.code, _message(found),
                                        model)) from None
        except (urllib.error.URLError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            if attempt == TRIES - 1 or time.monotonic() + wait >= deadline:
                raise JevError(f"could not reach TypeSafe at {base_url()}: "
                               f"{reason}") from None
        else:
            try:
                return json.loads(raw)
            except ValueError:
                raise JevError("TypeSafe's answer was not JSON") from None
        time.sleep(wait)
    raise JevError(f"TypeSafe took longer than {budget:.0f} seconds to "
                   "answer")


# --- Answers -----------------------------------------------------------------


def _clean(key: str, question: Question, found: Any) -> dict:
    """Jev's answer FOUND to QUESTION, in Flash's shape."""

    kind = question["type"]
    if not isinstance(found, dict):
        raise JevError(f"Jev's answer to {key!r} is not an object")
    if found.get("type", kind) != kind:
        raise JevError(f"Jev answered {key!r} as a {found.get('type')}, but "
                       f"it was asked as a {kind}")
    answer = {name: found[name] for name in ANSWER_KEYS[kind]
              if found.get(name) is not None}
    legend = answer.get("legend")
    if legend is not None and not (
            isinstance(legend, dict)
            and all(isinstance(v, str) for v in legend.values())):
        # Only a level given as more than text has a legend that is
        # not text, and the score says all the same.
        del answer["legend"]
    return answer


class Jev(Model):
    """Every question goes to Jev in one request, as it is made for."""

    name = "jev"

    def answer(self, state: Any,
               questions: dict[str, Question]) -> dict[str, Any]:
        model = model_name()
        reply = call("POST", SYSTEM_ONE_PATH, {
            "model": model, "state": state, "questions": questions,
        }, model=model)
        found = reply.get("answers") if isinstance(reply, dict) else None
        if not isinstance(found, dict):
            raise JevError("TypeSafe answered without answers")
        missing = [key for key in questions if key not in found]
        if missing:
            raise JevError("Jev left unanswered: " + ", ".join(missing))
        return {key: _clean(key, question, found[key])
                for key, question in questions.items()}


# --- /jev --------------------------------------------------------------------


def check(out: Any = None) -> int:
    """Say whether the key works and which models it can use."""

    out = out or sys.stdout
    try:
        listed = call("GET", MODELS_PATH, budget=15.0)
    except JevError as exc:
        text = str(exc)
        out.write(text[:1].upper() + text[1:] + ".\n")
        return 1
    models = listed.get("models") if isinstance(listed, dict) else None
    picked = model_name()
    out.write(f"The TypeSafe key works, at {base_url()}.\n")
    if not models:
        out.write("It can use no models yet.\n")
        return 0
    out.write("Models it can use:\n")
    names = []
    for found in models:
        if not isinstance(found, dict):
            continue
        name = str(found.get("name", "?"))
        names.append(name)
        line = f"  {name}"
        if found.get("release_date"):
            line += f"  ({found['release_date']})"
        if found.get("description"):
            line += f"  {found['description']}"
        if name == picked:
            line += "  <- picked"
        out.write(line + "\n")
    if picked not in names and picked != DEFAULT_MODEL:
        out.write(f"The model picked in the settings, {picked}, is not "
                  "one of them.\n")
    out.write("Use it with /systemone model @jev/jev\n")
    return 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["check"]:
        return check()
    return serve(Jev(), stdin=sys.stdin, stdout=sys.stdout)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
