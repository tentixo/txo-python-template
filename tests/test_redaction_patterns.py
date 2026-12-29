"""The shipped redaction file against the shapes in which this codebase holds secrets."""

from __future__ import annotations

import dataclasses
import json
import shutil
from pathlib import Path

import pytest
from txo_core.logs import load_redaction
from txo_core.paths import ProjectPaths

REPO = Path(__file__).resolve().parents[1]
SECRET = "hunter2XYZ"


@dataclasses.dataclass
class Login:
    user: str
    password: str
    token: str


@pytest.fixture(scope="module")
def redact(tmp_path_factory):
    root = tmp_path_factory.mktemp("repo")
    shutil.copytree(REPO / "config", root / "config")
    return load_redaction(ProjectPaths(root)).redact


@pytest.mark.parametrize("text", [
    json.dumps({"_client-secret": SECRET, "_password": SECRET, "_example-api-key": SECRET}),  # the loaded config
    str({"client_secret": SECRET, "password": SECRET, "refresh_token": SECRET}),              # a dict, logged
    repr(Login("u", SECRET, SECRET)),                                                          # a dataclass, logged
    f'password="{SECRET}" and clientSecret={SECRET}',
    f"API_KEY={SECRET} ApiKey={SECRET}",
    f"X-Api-Key: {SECRET}",
    f"Authorization: Basic {SECRET}",
    f"headers={{'Authorization': 'Bearer {SECRET}'}}",
    f"https://api.example/x?sig={SECRET}&code={SECRET}&page=2",
    f"Password={SECRET};Server=db",
])
def test_the_secret_does_not_survive(redact, text):
    assert SECRET not in redact(text), redact(text)


def test_ordinary_words_are_left_alone(redact):
    text = "bypass=1 compass=north page=2 company=Example AB status=ok"
    assert redact(text) == text
