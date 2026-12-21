"""The frozen-network harness itself: it fails clearly, skips only when told to, and cleans up."""

import os
import subprocess
import time

import pytest

from tests import frozen_network

FAILING_PROBE = "echo 'netem: no such qdisc' >&2; exit 2"


def test_a_failed_probe_fails_with_its_reason_and_the_opt_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(frozen_network, "PROBE", FAILING_PROBE)
    monkeypatch.delenv(frozen_network.OPT_OUT, raising=False)
    with pytest.raises(RuntimeError) as failed:
        frozen_network.check_namespaces()
    assert "netem: no such qdisc" in str(failed.value)
    assert "TRACKER_REQUIRE_NETNS=0" in str(failed.value)


def test_the_opt_out_skips_with_the_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(frozen_network, "PROBE", FAILING_PROBE)
    monkeypatch.setenv(frozen_network.OPT_OUT, "0")
    with pytest.raises(pytest.skip.Exception) as skipped:
        frozen_network.check_namespaces()
    assert "TRACKER_REQUIRE_NETNS=0 is set" in str(skipped.value)
    assert "netem: no such qdisc" in str(skipped.value)


@pytest.mark.parametrize("value", ["1", "false", "no", ""])
def test_only_zero_opts_out(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setattr(frozen_network, "PROBE", FAILING_PROBE)
    monkeypatch.setenv(frozen_network.OPT_OUT, value)
    with pytest.raises(RuntimeError):
        frozen_network.check_namespaces()


def test_the_real_probe_passes_here() -> None:
    """This machine runs the frozen-network test, so its probe must pass."""
    frozen_network.check_namespaces()


def test_freezing_after_the_shell_died_fails_at_once(tmp_path) -> None:
    os.mkfifo(tmp_path / "freeze")
    shell = subprocess.Popen(["true"])
    shell.wait()
    server = frozen_network.IsolatedReceiver(tmp_path, shell, tmp_path / "receiver.log")
    started = time.monotonic()
    with pytest.raises(RuntimeError, match="exited before the freeze"):
        server.freeze()
    assert time.monotonic() - started < 1


def test_stopping_waits_for_the_whole_group_and_kills_what_ignores_term(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(frozen_network, "STOP_SECONDS", 0.5)
    group = subprocess.Popen(["sh", "-c", "trap '' TERM; sleep 60 & sleep 60 & wait"], start_new_session=True)
    time.sleep(0.2)
    frozen_network._stop(group)
    with pytest.raises(ProcessLookupError):
        os.killpg(group.pid, 0)
