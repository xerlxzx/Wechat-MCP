"""The owner's override for one setup on an unvalidated 4.x build: named at prepare and run, typed on a terminal."""
import io
import json
from types import SimpleNamespace

import pytest

from tests.unit.test_setup_build_gate import plan_dirs, setup_case
from wechat_bridge.core.config import read_private_json, write_private_json
from wechat_bridge.core.errors import BridgeError
from wechat_bridge.core.next_action import for_error
from wechat_bridge.setup.prepare import SETUP_VALIDATED_BUILDS

BUILD, VERSION = "280001", "4.3.0"  # Synthetic: an unlisted 4.x build.


def prepare(tmp_path, build=BUILD, version=VERSION, override=BUILD):
    from wechat_bridge.setup.prepare import prepare_setup
    cfg, inventory, backend = setup_case(tmp_path)
    backend.set_release(build, version)
    return cfg, backend, lambda: prepare_setup(cfg, inventory, backend=backend, unvalidated_build=override)


def test_override_leaves_the_validated_builds_alone(tmp_path):
    cfg, backend, run = prepare(tmp_path)
    plan = run()
    assert BUILD not in SETUP_VALIDATED_BUILDS
    assert plan.unvalidated_build == BUILD
    assert plan.public_dict()["unvalidated_build"] == BUILD
    assert read_private_json(plan.directory / "plan.json")["unvalidated_build"] == BUILD


def test_plan_without_override_reports_none(tmp_path):
    cfg, backend, run = prepare(tmp_path, "270102", "4.1.15", None)
    assert run().public_dict()["unvalidated_build"] is None


@pytest.mark.parametrize("build, version, override", [
    (BUILD, VERSION, "280002"),      # names another build
    (BUILD, "5.0.0", BUILD),         # not a 4.x version
    (BUILD, "4.3", BUILD),           # not 4.x.y
    ("28000a", VERSION, "28000a"),   # not a build number
    (BUILD, VERSION, ""),            # empty
])
def test_override_must_name_the_installed_4x_build(tmp_path, build, version, override):
    cfg, backend, run = prepare(tmp_path, build, version, override)
    with pytest.raises(BridgeError, match="^unvalidated_build_mismatch$"):
        run()
    assert plan_dirs(cfg) == []


def test_unlisted_build_without_override_is_still_refused(tmp_path):
    cfg, backend, run = prepare(tmp_path, override=None)
    with pytest.raises(BridgeError, match="^setup_build_unvalidated$"):
        run()


def test_run_needs_the_same_override_as_the_plan(tmp_path):
    from wechat_bridge.setup.capture import run_capture
    cfg, backend, run = prepare(tmp_path)
    plan = run()
    backend.running = False
    for value in (None, "280002"):
        with pytest.raises(BridgeError, match="^unvalidated_build_mismatch$"):
            run_capture(plan, backend=backend, unvalidated_build=value)
    assert backend.signed == [] and not (cfg.state_dir / "setup/active.json").exists()
    result = run_capture(plan, backend=backend, unvalidated_build=BUILD)
    assert (result.status, result.recovery_status) == ("verified", "recovered")


def test_override_at_run_cannot_widen_a_plan_without_one(tmp_path):
    from wechat_bridge.setup.capture import run_capture
    cfg, backend, run = prepare(tmp_path, "270102", "4.1.15", None)
    plan = run()
    backend.running = False
    with pytest.raises(BridgeError, match="^unvalidated_build_mismatch$"):
        run_capture(plan, backend=backend, unvalidated_build="270102")
    assert backend.signed == []


def test_run_refuses_when_the_installed_build_changed(tmp_path):
    from wechat_bridge.setup.capture import run_capture
    cfg, backend, run = prepare(tmp_path)
    plan = run()
    backend.running = False
    backend.set_release("280002", VERSION)
    with pytest.raises(BridgeError, match="^unvalidated_build_mismatch$"):
        run_capture(plan, backend=backend, unvalidated_build=BUILD)
    assert backend.signed == [] and not plan.copy_path.exists()


def saved_plan(tmp_path, value):
    import uuid
    from wechat_bridge.core.config import ensure_private_dir
    cfg = SimpleNamespace(state_dir=tmp_path / "state")
    plan_id = str(uuid.uuid4())
    directory = cfg.state_dir / "setup" / plan_id
    ensure_private_dir(directory)
    data = {"version": 1, "plan_id": plan_id, "app_path": "/Applications/WeChat.app",
            "original_signature": "s", "source_fingerprint": "f", "expires_at": 1.0, "restore_original": True}
    if value != "absent": data["unvalidated_build"] = value
    write_private_json(directory / "plan.json", data)
    return cfg, plan_id


@pytest.mark.parametrize("value, expected", [("absent", None), (None, None), (BUILD, BUILD)])
def test_load_setup_reads_the_override(tmp_path, value, expected):
    from wechat_bridge.setup.prepare import load_setup
    cfg, plan_id = saved_plan(tmp_path, value)
    assert load_setup(cfg, plan_id).unvalidated_build == expected


@pytest.mark.parametrize("value", [280001, "../x", "", ["280001"]])
def test_load_setup_refuses_a_malformed_override(tmp_path, value):
    from wechat_bridge.setup.prepare import load_setup
    cfg, plan_id = saved_plan(tmp_path, value)
    with pytest.raises(BridgeError, match="^invalid_setup_plan$"):
        load_setup(cfg, plan_id)


def test_new_codes_have_actions():
    assert for_error("unvalidated_build_mismatch") == "fix_request"
    assert for_error("unvalidated_build_not_confirmed") == "ask_user"


# The CLI: the build number is typed on a terminal; there is no flag that skips it.

class Terminal(io.StringIO):
    def __init__(self, text, tty=True):
        super().__init__(text)
        self.tty = tty
    def isatty(self): return self.tty


@pytest.fixture
def cli_run(tmp_path, source_root, monkeypatch, capsys):
    from wechat_bridge import cli
    from wechat_bridge.setup import capture, prepare
    cfg = cli.create_config(tmp_path / "state", source_root)
    monkeypatch.setattr(prepare, "load_setup", lambda c, plan_id: SimpleNamespace(plan_id=plan_id, unvalidated_build=BUILD))
    calls = []
    def fake_run(plan, **kwargs):
        calls.append(kwargs)
        return capture.CaptureResult("verified", None, "recovered", True)
    monkeypatch.setattr(capture, "run_capture", fake_run)

    def run(typed, *, tty=True, flag=BUILD):
        monkeypatch.setattr("sys.stdin", Terminal(typed, tty))
        monkeypatch.setattr("sys.stderr", Terminal("", tty))
        argv = ["--state-dir", str(cfg.state_dir), "setup", "run", "--plan-id", "p"]
        if flag is not None: argv += ["--allow-unvalidated-build", flag]
        code = cli.main(argv)
        return code, json.loads(capsys.readouterr().out), calls
    return run


def test_cli_runs_after_the_build_number_is_typed(cli_run):
    code, result, calls = cli_run(BUILD + "\n")
    assert (code, result["status"]) == (0, "verified")
    assert calls == [{"unvalidated_build": BUILD}]


@pytest.mark.parametrize("typed, tty", [("280002\n", True), ("\n", True), ("", True), ("yes\n", True),
                                        (BUILD + "\n", False)])
def test_cli_refuses_without_the_typed_build_on_a_terminal(cli_run, typed, tty):
    code, result, calls = cli_run(typed, tty=tty)
    assert code == 2
    assert result == {"error": "unvalidated_build_not_confirmed", "next_action": "ask_user"}
    assert calls == []


def test_cli_refuses_a_flag_that_differs_from_the_plan_before_asking(cli_run):
    code, result, calls = cli_run(BUILD + "\n", flag="280002")
    assert (code, result["error"], result["next_action"]) == (2, "unvalidated_build_mismatch", "fix_request")
    assert calls == []


def test_cli_run_without_the_flag_passes_no_override(cli_run):
    code, result, calls = cli_run("", flag=None)
    assert calls == [{}]


def test_cli_prepare_passes_the_override(tmp_path, source_root, monkeypatch, capsys):
    from wechat_bridge import cli
    from wechat_bridge.setup import prepare
    cfg = cli.create_config(tmp_path / "state", source_root)
    monkeypatch.setattr(cli, "discover", lambda c: None)
    seen = []
    def fake_prepare(c, i, **kwargs):
        seen.append(kwargs)
        return SimpleNamespace(public_dict=lambda: {"plan_id": "p", "status": "prepared"})
    monkeypatch.setattr(prepare, "prepare_setup", fake_prepare)
    base = ["--state-dir", str(cfg.state_dir), "setup", "prepare"]
    assert cli.main(base + ["--allow-unvalidated-build", BUILD]) == 0
    assert cli.main(base) == 0
    assert seen == [{"unvalidated_build": BUILD}, {}]
    assert json.loads(capsys.readouterr().out.splitlines()[0])["next_action"] == "ask_user_consent_for_setup"
