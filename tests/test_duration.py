import argparse

import pytest

from scatch.cli import parse_duration


@pytest.mark.parametrize("text, seconds", [
    ("90", 90), ("1.5", 1.5), ("90s", 90), ("2m", 120),
    ("1m30s", 90), ("1h", 3600), ("1h2m3s", 3723),
])
def test_valid(text, seconds):
    assert parse_duration(text) == seconds


@pytest.mark.parametrize("text", ["", "m", "2x", "2 m", "1m30", "-5s"])
def test_invalid(text):
    with pytest.raises(argparse.ArgumentTypeError):
        parse_duration(text)
