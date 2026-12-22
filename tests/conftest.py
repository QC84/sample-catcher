"""Applied to every test, without having to ask for it."""

import pytest

from scatch import cli, daemon


@pytest.fixture(autouse=True)
def no_real_notifications(monkeypatch):
    """Running the tests must not pop up notifications on your desktop.

    Tests that check notifications replace `notify` again with their own fake.
    """
    monkeypatch.setattr(cli, "notify", lambda message: None)
    monkeypatch.setattr(daemon, "notify", lambda message: None)
