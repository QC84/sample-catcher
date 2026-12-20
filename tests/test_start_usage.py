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
