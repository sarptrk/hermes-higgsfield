"""G2: a nonzero CLI ``generate create`` is only known for a proven no-job failure.

The CLI can die *after* it submitted (a lost connection while ``--wait`` runs, a
crash, an unrecognized error). Its exit code alone proves nothing, so only the
kinds that mean "refused before admission" or "terminal, not charged" may leave
the dashboard's lock released.
"""

from __future__ import annotations

import pytest
from _bootstrap import PLUGIN
from fakes import FakeCompleted
from test_cli_credits import make_cli, run_generate

cli_mod = PLUGIN.cli_runner
errors_mod = PLUGIN.errors


def test_an_unrecognized_nonzero_exit_is_an_unknown_outcome():
    cli, _ = make_cli(FakeCompleted(1, "", "panic: runtime error: invalid memory address"))
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        run_generate(cli)
    error = caught.value
    assert error.kind == "api_error"
    assert error.outcome_unknown is True
    assert "may have been created" in error.message
    assert "dashboard" in error.hint


def test_a_lost_connection_after_create_is_an_unknown_outcome():
    cli, _ = make_cli(FakeCompleted(1, "", "Post \"https://api.higgsfield.ai/x\": EOF"))
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        run_generate(cli)
    assert caught.value.outcome_unknown is True


def test_a_logged_out_cli_failure_is_known():
    """The CLI refused before admission: nothing was created, no dashboard step."""
    cli, _ = make_cli(
        FakeCompleted(1, "", "Error: not authenticated. Run `higgsfield auth login`.")
    )
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        run_generate(cli)
    assert caught.value.kind == "auth_required"
    assert caught.value.outcome_unknown is False


def test_a_full_queue_failure_is_known():
    cli, _ = make_cli(FakeCompleted(1, "", "error: account_queue_full: queue is full"))
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        run_generate(cli)
    assert caught.value.kind == "account_queue_full"
    assert caught.value.outcome_unknown is False


def test_a_pre_spawn_invalid_input_is_known():
    """A reference the runner refuses itself never reaches the CLI."""
    cli, scripted = make_cli(FakeCompleted(0, ""))
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        run_generate(cli, image_url="/nonexistent/missing.png")
    assert caught.value.kind == "invalid_input"
    assert caught.value.outcome_unknown is False
    assert scripted.calls == []


def test_an_invalid_input_classified_from_the_exit_is_known(monkeypatch):
    """The exit branch consults the allowlist, it does not special-case auth."""
    cli, _ = make_cli(FakeCompleted(2, "usage: bad argument", ""))

    def classify(code, out, err):
        return errors_mod.HiggsfieldError("bad argument", "invalid_input")

    monkeypatch.setattr(cli_mod, "_failure_from_output", classify)
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        run_generate(cli)
    assert caught.value.kind == "invalid_input"
    assert caught.value.outcome_unknown is False


def test_the_allowlist_names_only_no_job_kinds():
    assert cli_mod._CLI_NO_JOB_KINDS == frozenset(
        {
            "auth_required",
            "workspace_missing",
            "invalid_input",
            "cost_limit",
            "account_queue_full",
            "plan_required",
            "insufficient_balance",
            "content_policy",
            "nsfw",
            "canceled",
        }
    )
    assert "api_error" not in cli_mod._CLI_NO_JOB_KINDS
    assert "timeout" not in cli_mod._CLI_NO_JOB_KINDS
