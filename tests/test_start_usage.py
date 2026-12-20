import pytest

from scatch import cli


@pytest.mark.parametrize("argv, missing", [
    (["start"], "--buffer, --dir, --format"),
    (["start", "--dir", "/tmp", "--format", "wav"], "--buffer"),
    (["start", "--buffer", "2m", "--format", "flac"], "--dir"),
    (["start", "--buffer", "2m", "--dir", "/tmp"], "--format"),
])
def test_start_explains_missing_flags(argv, missing, capsys):
    assert cli.main(argv) == 2
    out = capsys.readouterr().out
    assert f"Missing: {missing}\n" in out
    assert "Example:" in out  # the usage text follows


def test_describe_source_none():
    assert "unconnected" in cli.describe_source("none")


def test_describe_source_default_names_output(monkeypatch):
    monkeypatch.setattr(cli, "default_output_name", lambda: "Built-in Audio")
    text = cli.describe_source("default")
    assert "default output plays (now: Built-in Audio)" in text
    assert "--connect none" in text


def test_describe_source_default_without_wpctl(monkeypatch):
    monkeypatch.setattr(cli, "default_output_name", lambda: None)
    assert "default output plays." in cli.describe_source("default")
