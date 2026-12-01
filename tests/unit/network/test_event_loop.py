import pytest

from network.tcp import event_loop


def test_uvloop_is_rejected_on_windows(monkeypatch):
    monkeypatch.setenv("DSM_EVENT_LOOP", "uvloop")
    monkeypatch.setattr(event_loop.sys, "platform", "win32")
    with pytest.raises(RuntimeError, match="not supported on Windows"):
        event_loop.run(lambda: None)


def test_invalid_event_loop_setting_is_explicit(monkeypatch):
    monkeypatch.setenv("DSM_EVENT_LOOP", "other")
    with pytest.raises(ValueError, match="DSM_EVENT_LOOP"):
        event_loop.run(lambda: None)
