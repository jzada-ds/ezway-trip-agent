"""The budget ledger is the only thing standing between a bug and a paid request."""

import json
import multiprocessing
import threading

import pytest

from trip_quest.ledger import (
    USD,
    AlertPause,
    BudgetExceeded,
    BudgetLedger,
    LedgerCorrupt,
    LedgerMissing,
)


@pytest.fixture
def ledger(tmp_path):
    return BudgetLedger.create(tmp_path / "ledger.jsonl", cap=5 * USD, alert=3 * USD)


def reopen(ledger):
    return BudgetLedger.open(ledger.path, cap=ledger.cap, alert=ledger.alert)


def test_open_reservation_counts_as_spending(ledger):
    ledger.reserve(1 * USD, run_id="r", model="m")
    assert ledger.committed() == 1 * USD


def test_settling_replaces_the_reservation_with_the_real_cost(ledger):
    rid = ledger.reserve(1 * USD, run_id="r", model="m")
    ledger.settle(rid, USD // 10, usage={"input_tokens": 1})
    assert ledger.committed() == USD // 10


def test_real_cost_above_the_reservation_is_still_recorded(ledger):
    rid = ledger.reserve(1 * USD, run_id="r", model="m")
    ledger.settle(rid, 2 * USD, usage={})
    assert ledger.committed() == 2 * USD


def test_request_that_could_cross_the_cap_is_refused_and_not_recorded(tmp_path):
    ledger = BudgetLedger.create(tmp_path / "l.jsonl", cap=5 * USD, alert=5 * USD)
    ledger.reserve(4 * USD, run_id="r", model="m")
    before = ledger.path.read_bytes()
    with pytest.raises(BudgetExceeded):
        ledger.reserve(1 * USD + 1, run_id="r", model="m")
    assert ledger.path.read_bytes() == before


def test_request_that_lands_exactly_on_the_cap_is_allowed(tmp_path):
    ledger = BudgetLedger.create(tmp_path / "l.jsonl", cap=5 * USD, alert=5 * USD)
    ledger.reserve(5 * USD, run_id="r", model="m")
    assert ledger.committed() == 5 * USD


def test_failed_request_is_assumed_billed_in_full(ledger):
    rid = ledger.reserve(1 * USD, run_id="r", model="m")
    ledger.fail(rid, error="ReadTimeout")
    assert ledger.committed() == 1 * USD


def test_spending_survives_a_restart(ledger):
    ledger.settle(ledger.reserve(1 * USD, run_id="r", model="m"), USD // 2, usage={})
    ledger.reserve(1 * USD, run_id="crashed-before-settling", model="m")
    assert reopen(ledger).committed() == USD // 2 + 1 * USD


def test_missing_ledger_is_an_error_and_not_a_zero_balance(tmp_path):
    with pytest.raises(LedgerMissing):
        BudgetLedger.open(tmp_path / "gone.jsonl", cap=5 * USD, alert=3 * USD)


def test_creating_over_an_existing_ledger_is_refused(ledger):
    with pytest.raises(FileExistsError):
        BudgetLedger.create(ledger.path, cap=5 * USD, alert=3 * USD)


@pytest.mark.parametrize("damage", ['{"event": "reserve", "id": ', '{"event": "mystery"}\n', '[]\n'])
def test_damaged_ledger_blocks_spending(ledger, damage):
    with ledger.path.open("a", encoding="utf-8") as f:
        f.write(damage)
    with pytest.raises(LedgerCorrupt):
        reopen(ledger).reserve(1, run_id="r", model="m")


def test_reaching_the_alert_pauses_until_acknowledged(ledger):
    ledger.settle(ledger.reserve(3 * USD, run_id="r", model="m"), 3 * USD, usage={})
    with pytest.raises(AlertPause):
        ledger.reserve(1, run_id="r", model="m")
    ledger.acknowledge_alert()
    ledger.reserve(1, run_id="r", model="m")


def test_settling_twice_is_refused(ledger):
    rid = ledger.reserve(1 * USD, run_id="r", model="m")
    ledger.settle(rid, 1, usage={})
    with pytest.raises(LedgerCorrupt):
        ledger.settle(rid, 0, usage={})


def test_subscription_usage_is_logged_but_not_charged_to_the_api_budget(ledger):
    ledger.record_subscription(run_id="r", model="m", equivalent=2 * USD, usage={"input_tokens": 7})
    assert ledger.committed() == 0
    last = json.loads(ledger.path.read_text(encoding="utf-8").splitlines()[-1])
    assert (last["event"], last["billing"], last["usage"]) == ("subscription", "subscription", {"input_tokens": 7})


def test_threads_cannot_overcommit_together(tmp_path):
    ledger = BudgetLedger.create(tmp_path / "l.jsonl", cap=5 * USD, alert=5 * USD)
    outcomes = []

    def spend():
        try:
            BudgetLedger.open(ledger.path, cap=ledger.cap, alert=ledger.alert).reserve(1 * USD, run_id="t", model="m")
            outcomes.append("ok")
        except BudgetExceeded:
            outcomes.append("refused")

    threads = [threading.Thread(target=spend) for _ in range(12)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert (outcomes.count("ok"), outcomes.count("refused")) == (5, 7)


def _spend_in_another_process(path):
    try:
        BudgetLedger.open(path, cap=5 * USD, alert=5 * USD).reserve(2 * USD, run_id="p", model="m")
        return True
    except BudgetExceeded:
        return False


def test_processes_cannot_overcommit_together(tmp_path):
    path = BudgetLedger.create(tmp_path / "l.jsonl", cap=5 * USD, alert=5 * USD).path
    with multiprocessing.get_context("spawn").Pool(4) as pool:
        assert sum(pool.map(_spend_in_another_process, [path] * 4)) == 2
