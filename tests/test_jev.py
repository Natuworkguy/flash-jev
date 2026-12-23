"""Tests for the Jev extension, against a stand-in for TypeSafe's API."""

# pylint: disable=C0116

import io
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from flash import systemone_api as api

import jev

HERE = Path(__file__).resolve().parent.parent

YES_NO = {"type": "noul", "instructions": "Is this safe to run?",
          "criteria": {"true": "Safe", "false": "Unsafe"}}
CHOICE = {"type": "choice", "instructions": "Which team?",
          "criteria": {"billing": "Payments", "technical": "Bugs"}}
SCORE = {"type": "score", "instructions": "How urgent?",
         "criteria": ["Routine", "Soon", "Urgent"]}
QUESTIONS = {"safe": YES_NO, "team": CHOICE, "urgency": SCORE}
STATE = {"request": "tidy the build folder", "tool": "shell",
         "arguments": "{\"command\": \"rm -rf build\"}"}

# What TypeSafe answers, as its own example has it.
ANSWERS = {
    "safe": {"type": "noul", "noul": 0.82},
    "team": {"type": "choice", "choice": "billing",
             "probabilities": {"billing": 0.985, "technical": 0.012},
             "confidence": 0.922},
    "urgency": {"type": "score", "score": 0.815,
                "legend": {"0": "Routine", "1": "Soon", "2": "Urgent"},
                "probabilities": {"0": 0.378, "1": 0.429, "2": 0.193},
                "confidence": 0.046},
}


class TypeSafe:
    """A stand-in for the API: answers from REPLIES in turn, the last one
    from then on, and keeps every request it gets."""

    def __init__(self):
        self.replies = [(200, {"model": "jev-latest", "answers": ANSWERS,
                               "usage": {"input_tokens": 841,
                                         "output_tokens": 4}}, {})]
        self.requests = []
        stand_in = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                stand_in.requests.append({
                    "method": self.command, "path": self.path,
                    "headers": dict(self.headers),
                    "body": json.loads(body) if body else None})
                n = min(len(stand_in.requests), len(stand_in.replies)) - 1
                status, reply, headers = stand_in.replies[n]
                raw = json.dumps(reply).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = _answer

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever,
                         daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def typesafe(monkeypatch):
    stand_in = TypeSafe()
    for name in ("FLASH_SETTING_API_KEY", "FLASH_SETTING_MODEL",
                 "FLASH_SETTING_BASE_URL", "TYPESAFE_API_KEY",
                 "TYPESAFE_BASE_URL", "TYPESAFE_DEFAULT_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FLASH_SETTING_API_KEY", "ts-test-key")
    monkeypatch.setenv("FLASH_SETTING_BASE_URL", stand_in.url)
    monkeypatch.setattr(jev, "_backoff", lambda attempt: 0.01)
    yield stand_in
    stand_in.close()


def ask(questions=None, state=None):
    out = io.StringIO()
    jev.serve(jev.Jev(), stdin=io.StringIO(json.dumps({
        "model": "jev", "state": state or STATE,
        "questions": questions or QUESTIONS})), stdout=out)
    return json.loads(out.getvalue())


class TestAnswers:
    def test_every_question_goes_in_one_request(self, typesafe):
        ask()

        [sent] = typesafe.requests
        assert sent["method"] == "POST"
        assert sent["path"] == "/v1/systemone"
        assert sent["headers"]["Authorization"] == "Bearer ts-test-key"
        assert sent["body"] == {"model": "jev-latest", "state": STATE,
                                "questions": QUESTIONS}

    def test_answers_come_back_in_flash_s_shape_and_pass_its_checks(
            self, typesafe):
        reply = ask()

        assert reply == {"answers": {
            "safe": {"noul": 0.82},
            "team": {"choice": "billing",
                     "probabilities": {"billing": 0.985, "technical": 0.012},
                     "confidence": 0.922},
            "urgency": {"score": 0.815,
                        "legend": {"0": "Routine", "1": "Soon",
                                   "2": "Urgent"},
                        "probabilities": {"0": 0.378, "1": 0.429,
                                          "2": 0.193},
                        "confidence": 0.046},
        }}
        assert api.check_answers(QUESTIONS, reply["answers"])

    def test_the_model_picked_in_the_settings_answers(self, typesafe,
                                                      monkeypatch):
        monkeypatch.setenv("FLASH_SETTING_MODEL", "jev-2026-10-01")

        ask()

        assert typesafe.requests[0]["body"]["model"] == "jev-2026-10-01"

    def test_the_sdk_s_variables_count_when_settings_are_left_alone(
            self, typesafe, monkeypatch):
        monkeypatch.setenv("FLASH_SETTING_API_KEY", "")
        monkeypatch.setenv("FLASH_SETTING_MODEL", "jev-latest")
        monkeypatch.setenv("TYPESAFE_API_KEY", "ts-from-env")
        monkeypatch.setenv("TYPESAFE_DEFAULT_MODEL", "jev-pinned")

        ask()

        sent = typesafe.requests[0]
        assert sent["headers"]["Authorization"] == "Bearer ts-from-env"
        assert sent["body"]["model"] == "jev-pinned"

    def test_a_question_left_out_is_an_error(self, typesafe):
        typesafe.replies = [(200, {"answers": {"safe": ANSWERS["safe"]}},
                             {})]

        reply = ask()

        assert reply == {"error": "Jev left unanswered: team, urgency"}

    def test_an_answer_of_the_wrong_type_is_an_error(self, typesafe):
        typesafe.replies = [(200, {"answers": {
            **ANSWERS, "safe": {"type": "score", "score": 1}}}, {})]

        assert "asked as a noul" in ask()["error"]

    def test_a_choice_not_offered_is_refused_by_flash_s_checks(
            self, typesafe):
        typesafe.replies = [(200, {"answers": {
            **ANSWERS, "team": {"type": "choice", "choice": "sales"}}}, {})]

        assert "sales" in ask()["error"]


class TestFailures:
    def test_no_key_sends_nothing_and_says_where_to_put_one(
            self, typesafe, monkeypatch):
        monkeypatch.setenv("FLASH_SETTING_API_KEY", "")

        reply = ask()

        assert "no TypeSafe API key" in reply["error"]
        assert "TYPESAFE_API_KEY" in reply["error"]
        assert typesafe.requests == []

    def test_a_refused_key_says_so(self, typesafe):
        typesafe.replies = [(401, {"error": {"message": "Invalid API key"}},
                             {})]

        reply = ask()

        assert "did not accept the API key (Invalid API key)" in \
            reply["error"]
        assert len(typesafe.requests) == 1

    def test_an_unknown_model_points_at_the_list(self, typesafe):
        typesafe.replies = [(404, {"detail": "model not found"}, {})]

        assert "/jev lists the models" in ask()["error"]

    def test_a_busy_server_is_tried_again(self, typesafe):
        typesafe.replies = [
            (429, {"error": "slow down"}, {"Retry-After": "0"}),
            (503, {"error": "busy"}, {}),
            typesafe.replies[0],
        ]

        reply = ask()

        assert "answers" in reply
        assert len(typesafe.requests) == 3
        headers = {k.lower(): v
                   for k, v in typesafe.requests[2]["headers"].items()}
        assert headers["x-typesafe-retry-count"] == "2"

    def test_still_busy_after_the_tries_says_so(self, typesafe):
        typesafe.replies = [(429, {"error": "slow down"}, {})]

        reply = ask()

        assert "rate limit" in reply["error"]
        assert len(typesafe.requests) == jev.TRIES

    def test_a_long_retry_after_is_not_waited_out(self, typesafe):
        typesafe.replies = [(429, {"error": "slow down"},
                             {"Retry-After": "120"})]

        assert "rate limit" in ask()["error"]
        assert len(typesafe.requests) == 1

    def test_no_server_says_where_it_looked(self, typesafe, monkeypatch):
        monkeypatch.setenv("FLASH_SETTING_BASE_URL", "http://127.0.0.1:9")

        assert "could not reach TypeSafe at http://127.0.0.1:9" in \
            ask()["error"]


class TestCheck:
    def test_lists_the_models_the_key_can_use(self, typesafe):
        typesafe.replies = [(200, {"models": [
            {"name": "jev-latest", "description": "Newest Jev",
             "release_date": "2026-10-01"},
            {"name": "jev-2026-06-01", "description": "Earlier Jev",
             "release_date": "2026-06-01"},
        ]}, {})]
        out = io.StringIO()

        assert jev.check(out) == 0

        text = out.getvalue()
        assert typesafe.requests[0]["path"] == "/v1/models"
        assert "The TypeSafe key works" in text
        assert "jev-latest  (2026-10-01)  Newest Jev  <- picked" in text
        assert "/systemone model @jev/jev" in text

    def test_a_bad_key_is_said_plainly(self, typesafe):
        typesafe.replies = [(401, {"error": "Invalid API key"}, {})]
        out = io.StringIO()

        assert jev.check(out) == 1
        assert out.getvalue().startswith("TypeSafe did not accept")


def test_flash_installs_it_and_asks_it(typesafe, tmp_path):
    """The whole way: Flash installs the extension from this folder and
    puts System One questions to @jev/jev."""

    script = f"""
import json, os
from flash import extensions, systemone
folder = {str(HERE)!r}
checkout = extensions.fetch("path@" + folder)
try:
    ext = extensions.install(checkout, "path@" + folder)
finally:
    extensions.discard(checkout)
extensions.set_setting(ext, "api_key", "ts-installed")
extensions.set_setting(ext, "base_url", {typesafe.url!r})
asked = json.loads(os.environ["ASKED"])
print(json.dumps({{
    "models": systemone.extension_models(),
    "answers": systemone.ask("", asked["state"], asked["questions"],
                             name="@jev/jev"),
}}))
"""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("FLASH_", "TYPESAFE_"))}
    env.update(HOME=str(tmp_path), USERPROFILE=str(tmp_path),
               PYTHONPATH=os.pathsep.join(sys.path),
               ASKED=json.dumps({"state": STATE, "questions": QUESTIONS}))
    done = subprocess.run([sys.executable, "-c", script], env=env,
                          capture_output=True, text=True, timeout=120,
                          check=False)

    assert done.returncode == 0, done.stderr
    found = json.loads(done.stdout.strip().splitlines()[-1])
    assert found["models"] == ["@jev/jev"]
    assert found["answers"]["team"]["choice"] == "billing"
    assert found["answers"]["safe"] == {"noul": 0.82}
    assert typesafe.requests[0]["headers"]["Authorization"] == \
        "Bearer ts-installed"
