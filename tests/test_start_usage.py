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


def test_describe_source_names_default_output(monkeypatch):
    monkeypatch.setattr(cli, "default_output_name", lambda: "Built-in Audio")
    text = cli.describe_source(cli.DEFAULT_SOURCE)
    assert "Recording: what you hear on your default output (Built-in Audio)." in text
    assert "qpwgraph" in text


def test_describe_source_without_wpctl(monkeypatch):
    monkeypatch.setattr(cli, "default_output_name", lambda: None)
    assert "on your default output." in cli.describe_source(cli.DEFAULT_SOURCE)


def test_describe_custom_source():
    assert "Recording: source mic.monitor." in cli.describe_source("mic.monitor")
