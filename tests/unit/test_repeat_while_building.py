"""CLI reads repeat a call that ended with index_building in one process, bounded in rounds and seconds."""
import json

import pytest

from wechat_bridge.core import budget
from wechat_bridge.core.errors import BridgeError


class Building:
    """A call that raises index_building `times` times, then returns; records the deadline of each round."""

    def __init__(self, times, result=None):
        self.times, self.result, self.deadlines = times, result, []

    def __call__(self, *args, **kwargs):
        self.deadlines.append(budget.deadline())
        if len(self.deadlines) <= self.times:
            raise BridgeError("index_building")
        return self.result


def test_a_call_that_builds_twice_returns_on_the_third_round_with_a_new_budget_each_round(monkeypatch):
    ticks = iter(range(1000))
    monkeypatch.setattr(budget, "now", lambda: float(next(ticks)))
    call = Building(2, {"items": []})
    assert budget.repeat_while_building(call) == {"items": []}
    assert len(call.deadlines) == 3 and None not in call.deadlines and len(set(call.deadlines)) == 3


def test_without_its_own_budget_the_call_opens_its_own():
    call = Building(1, "done")
    assert budget.repeat_while_building(call, own_budget=False) == "done"
    assert call.deadlines == [None, None]


def test_the_round_bound_raises_the_last_index_building():
    call = Building(100)
    with pytest.raises(BridgeError) as raised:
        budget.repeat_while_building(call, rounds=4)
    assert raised.value.code == "index_building" and len(call.deadlines) == 4


def test_the_time_bound_raises_the_last_index_building(monkeypatch):
    clock = [0.0]

    def tick():
        clock[0] += 7.0
        return clock[0]
    monkeypatch.setattr(budget, "now", tick)
    call = Building(100)
    with pytest.raises(BridgeError) as raised:
        budget.repeat_while_building(call, seconds=20.0)
    assert raised.value.code == "index_building" and 1 < len(call.deadlines) < budget.REPEAT_ROUNDS


def test_other_errors_are_not_repeated():
    calls = []

    def busy():
        calls.append(1)
        raise BridgeError("call_timeout")
    with pytest.raises(BridgeError) as raised:
        budget.repeat_while_building(busy)
    assert raised.value.code == "call_timeout" and calls == [1]


class FakeRepository:
    """Stands in for LiveRepository: each method builds `times` times, then answers; counts constructions."""
    made = []
    times = 2

    def __init__(self, config):
        FakeRepository.made.append(self)
        self.search_messages = Building(self.times, {"items": [], "search_source": "text_index"})
        self.sql = Building(self.times, {"columns": ["n"], "rows": [[1]]})


@pytest.fixture
def cli_case(tmp_path, monkeypatch):
    from tests.support.accounts import import_case
    from wechat_bridge.search import live
    cfg = import_case(tmp_path)
    FakeRepository.made = []
    monkeypatch.setattr(live, "LiveRepository", FakeRepository)
    return ["--state-dir", str(cfg.state_dir)]


@pytest.mark.parametrize("command, method, expected", [
    (["search", "invoice"], "search_messages", {"items": [], "search_source": "text_index"}),
    (["sql", "SELECT 1 AS n"], "sql", {"columns": ["n"], "rows": [[1]]})])
def test_cli_reads_repeat_through_one_repository_until_the_build_ends(cli_case, capsys, command, method, expected):
    from wechat_bridge.cli import main
    assert main(cli_case + command) == 0
    assert json.loads(capsys.readouterr().out) == expected
    assert len(FakeRepository.made) == 1
    deadlines = getattr(FakeRepository.made[0], method).deadlines
    assert len(deadlines) == 3 and None not in deadlines and len(set(deadlines)) == 3


def test_cli_search_that_never_finishes_prints_index_building_and_call_again(cli_case, capsys, monkeypatch):
    from wechat_bridge.cli import main
    monkeypatch.setattr(FakeRepository, "times", 10 ** 6)
    monkeypatch.setattr(budget, "REPEAT_ROUNDS", 3)
    assert main(cli_case + ["search", "invoice"]) == 2
    assert json.loads(capsys.readouterr().out) == {"error": "index_building", "next_action": "call_again"}
    assert len(FakeRepository.made) == 1 and len(FakeRepository.made[0].search_messages.deadlines) == 3


def test_cli_cdn_download_repeats_its_read_through_one_service(cli_case, capsys, monkeypatch):
    from wechat_bridge.cli import main
    from wechat_bridge.mcp import service
    made = []

    class FakeService:
        def __init__(self, config):
            made.append(self)
            self.cdn_download = Building(2, {"status": "downloaded"})
    monkeypatch.setattr(service, "ToolService", FakeService)
    assert main(cli_case + ["cdn-download", "attachment_" + "0" * 64]) == 0
    assert json.loads(capsys.readouterr().out) == {"status": "downloaded"}
    # The service opens the budget of each read itself, so no outer budget caps the download.
    assert len(made) == 1 and made[0].cdn_download.deadlines == [None, None, None]
