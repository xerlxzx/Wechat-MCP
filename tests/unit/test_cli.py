import json


def test_missing_manifest_returns_setup_required(tmp_path, source_root, capsys):
    from wechat_bridge.core.config import create_config
    from wechat_bridge.cli import main
    cfg = create_config(tmp_path / "state", source_root)
    code = main(["--state-dir", str(cfg.state_dir), "verify-keys"])
    assert code == 2
    assert json.loads(capsys.readouterr().out)["error"] == "setup_required"


def test_inspect_schema_prints_aggregates_only(tmp_path, capsys):
    from tests.support.schemas import account_case
    from wechat_bridge.cli import main
    cfg = account_case(tmp_path)
    assert main(["--state-dir", str(cfg.state_dir), "inspect-schema"]) == 0
    output = capsys.readouterr().out
    assert json.loads(output)["schema_count"] == 6
    assert "fictional" not in output
    assert "Msg_" not in output
    assert str(cfg.account_root) not in output


def test_archive_cli_refresh_and_status_are_redacted(tmp_path, capsys):
    from tests.integration.test_importer import import_case
    from wechat_bridge.cli import main
    cfg = import_case(tmp_path)
    args = ['--state-dir', str(cfg.state_dir)]
    assert main(args + ['archive-status']) == 2
    assert json.loads(capsys.readouterr().out)['ready_for_local_queries'] is False
    assert main(args + ['archive-refresh']) == 0
    output = capsys.readouterr().out
    assert json.loads(output)['counts']['messages'] == 3
    assert 'missing_conversation_ids' not in output
    for private in ('fictional', '发票', 'Msg_', str(cfg.account_root), 'source_fingerprint'):
        assert private not in output
    assert main(args + ['archive-status']) == 0
    status = json.loads(capsys.readouterr().out)
    assert status['ready_for_local_queries']
    assert not status['stale']


def test_archive_cli_failure_preserves_prior_generation(tmp_path, capsys):
    from tests.integration.test_importer import import_case
    from wechat_bridge.cli import main
    cfg = import_case(tmp_path); args = ['--state-dir', str(cfg.state_dir)]
    assert main(args + ['archive-refresh']) == 0
    first = json.loads(capsys.readouterr().out)
    (cfg.state_dir / 'keys.json').unlink()
    assert main(args + ['archive-refresh']) == 2
    failed = json.loads(capsys.readouterr().out)
    assert failed['status'] == 'failed'
    assert failed['active_generation'] == first['active_generation']


def test_archive_watch_cancellation_is_redacted(tmp_path, capsys, monkeypatch):
    from tests.integration.test_importer import import_case, factory
    from wechat_bridge.archive.importer import refresh_archive
    from wechat_bridge.cli import main
    cfg = import_case(tmp_path); refresh_archive(cfg, adapter_factory=factory)
    def interrupt(*args):
        raise KeyboardInterrupt
    monkeypatch.setattr('wechat_bridge.archive.watcher.ArchiveWatcher.run', interrupt)
    assert main(['--state-dir', str(cfg.state_dir), 'archive-watch']) == 130
    assert json.loads(capsys.readouterr().out) == {'error': 'operation_cancelled', 'next_action': 'retry_later'}


def test_search_cli_is_explicit_private_content_with_limit_validation(tmp_path, capsys):
    from tests.integration.test_importer import import_case
    from wechat_bridge.cli import main
    cfg = import_case(tmp_path); args = ['--state-dir', str(cfg.state_dir)]
    assert main(args + ['archive-refresh']) == 0; capsys.readouterr()
    assert main(args + ['search-index']) == 0; capsys.readouterr()
    assert main(args + ['search', '发票', '--limit', '1']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['items'][0]['excerpt'] == '发票 invoice'
    assert main(args + ['search', '发票', '--limit', '201']) == 2
    assert json.loads(capsys.readouterr().out) == {'error': 'invalid_limit', 'next_action': 'fix_request'}


def test_serve_without_config_starts_degraded_and_prints_nothing(tmp_path, capsys, monkeypatch):
    from wechat_bridge.cli import main
    started = {}
    monkeypatch.setattr('wechat_bridge.mcp.server.serve',
                        lambda config, **kwargs: started.update(config=config, **kwargs))
    state = tmp_path.resolve() / 'missing'
    assert main(['--state-dir', str(state), 'serve']) == 0
    assert started == {'config': None, 'state_dir': state, 'watch': True, 'enable_send': False}
    output = capsys.readouterr()
    assert output.out == '' and output.err == ''


def test_server_startup_failure_never_prints_nonprotocol_stdout(tmp_path, capsys, monkeypatch):
    from wechat_bridge.cli import main
    from wechat_bridge.core.errors import BridgeError

    def fail(*args, **kwargs):
        raise BridgeError('state_unreadable')
    monkeypatch.setattr('wechat_bridge.mcp.server.serve', fail)
    assert main(['--state-dir', str(tmp_path.resolve() / 'missing'), 'serve']) == 2
    output = capsys.readouterr()
    assert output.out == ''
    assert json.loads(output.err) == {'error': 'state_unreadable', 'next_action': 'stop_and_report'}


def test_unexpected_exception_prints_redacted_internal_error(tmp_path, source_root, capsys, monkeypatch):
    from wechat_bridge.core.config import create_config
    from wechat_bridge.cli import main
    private = str(tmp_path / "private-account-folder")
    # A saved config with a temporary account root, so discover never lists the host's accounts.
    cfg = create_config(tmp_path / "state", source_root)

    def fail(*args, **kwargs):
        raise PermissionError(13, "denied", private)
    monkeypatch.setattr("wechat_bridge.cli.discover", fail)
    assert main(["--state-dir", str(cfg.state_dir), "discover"]) == 2
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {"error": "internal_error", "next_action": "stop_and_report"}
    assert private not in captured.out + captured.err


def test_every_cli_subcommand_has_a_help_line():
    import argparse
    from wechat_bridge.cli import build_parser

    def check(parser):
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                helps = {choice.dest: choice.help for choice in action._choices_actions}
                assert set(helps) == set(action.choices)
                assert all(helps.values()), helps
                for sub in action.choices.values():
                    check(sub)
    check(build_parser())


def _stub_verify(monkeypatch, ready):
    from types import SimpleNamespace
    from wechat_bridge.source import keys
    coverage = SimpleNamespace(ready=ready, public_dict=lambda: {"ready": ready, "issues": []}, statuses=lambda: ())
    monkeypatch.setattr(keys, "load_manifest", lambda path: object())
    monkeypatch.setattr(keys, "verify_keys", lambda *a, **k: coverage)
    monkeypatch.setattr(keys, "publish_verified_manifest", lambda *a, **k: None)


def test_verify_keys_success_points_to_archive_refresh_then_none(tmp_path, capsys, monkeypatch):
    from tests.integration.test_importer import import_case, factory
    from wechat_bridge.archive.importer import refresh_archive
    from wechat_bridge.cli import main
    cfg = import_case(tmp_path)
    args = ["--state-dir", str(cfg.state_dir)]
    with monkeypatch.context() as stub:
        _stub_verify(stub, True)
        assert main(args + ["verify-keys"]) == 0
        assert json.loads(capsys.readouterr().out)["next_action"] == "run_archive_refresh"
    assert refresh_archive(cfg, adapter_factory=factory)["status"] == "complete"
    with monkeypatch.context() as stub:
        _stub_verify(stub, True)
        assert main(args + ["verify-keys"]) == 0
        assert json.loads(capsys.readouterr().out)["next_action"] == "none"


def test_verify_keys_incomplete_coverage_asks_for_setup_consent(tmp_path, source_root, capsys, monkeypatch):
    from wechat_bridge.core.config import create_config
    from wechat_bridge.cli import main
    cfg = create_config(tmp_path / "state", source_root)
    (cfg.state_dir / "keys.json").write_text("{}")
    _stub_verify(monkeypatch, False)
    assert main(["--state-dir", str(cfg.state_dir), "verify-keys"]) == 2
    assert json.loads(capsys.readouterr().out)["next_action"] in {"ask_user_consent_for_setup", "wait_for_project_update"}


def test_verify_keys_error_carries_next_action(tmp_path, source_root, capsys):
    from wechat_bridge.core.config import create_config
    from wechat_bridge.cli import main
    cfg = create_config(tmp_path / "state", source_root)
    assert main(["--state-dir", str(cfg.state_dir), "verify-keys"]) == 2
    assert json.loads(capsys.readouterr().out)["next_action"] in {"ask_user_consent_for_setup", "wait_for_project_update"}


def _setup_cli(tmp_path, source_root, monkeypatch):
    from types import SimpleNamespace
    from wechat_bridge import cli
    from wechat_bridge.setup import prepare
    cfg = cli.create_config(tmp_path / "state", source_root)
    monkeypatch.setattr(cli, "discover", lambda c: None)
    monkeypatch.setattr(prepare, "load_setup", lambda c, plan_id: SimpleNamespace(plan_id=plan_id))
    return cfg, ["--state-dir", str(cfg.state_dir)]


def test_setup_prepare_next_action_is_consent_and_failure_uses_error_code(tmp_path, source_root, capsys, monkeypatch):
    from types import SimpleNamespace
    from wechat_bridge.cli import main
    from wechat_bridge.core.errors import BridgeError
    from wechat_bridge.setup import prepare
    cfg, args = _setup_cli(tmp_path, source_root, monkeypatch)
    monkeypatch.setattr(prepare, "prepare_setup", lambda c, i: SimpleNamespace(public_dict=lambda: {"plan_id": "p", "status": "prepared"}))
    assert main(args + ["setup", "prepare"]) == 0
    assert json.loads(capsys.readouterr().out)["next_action"] == "ask_user_consent_for_setup"

    def refuse(c, i):
        raise BridgeError("setup_busy")
    monkeypatch.setattr(prepare, "prepare_setup", refuse)
    assert main(args + ["setup", "prepare"]) == 2
    assert json.loads(capsys.readouterr().out)["next_action"] == "retry_later"


def test_setup_run_next_action(tmp_path, source_root, capsys, monkeypatch):
    from wechat_bridge.cli import main
    from wechat_bridge.setup import capture
    cfg, args = _setup_cli(tmp_path, source_root, monkeypatch)
    monkeypatch.setattr(capture, "run_capture", lambda plan: capture.CaptureResult("verified", None, "recovered", True))
    assert main(args + ["setup", "run", "--plan-id", "p"]) == 0
    assert json.loads(capsys.readouterr().out)["next_action"] == "run_verify_keys"
    monkeypatch.setattr(capture, "run_capture", lambda plan: capture.CaptureResult("capture_timeout", None, "recovered", True))
    assert main(args + ["setup", "run", "--plan-id", "p"]) == 2
    assert json.loads(capsys.readouterr().out)["next_action"] in {"ask_user_consent_for_setup", "wait_for_project_update"}
    monkeypatch.setattr(capture, "run_capture", lambda plan: capture.CaptureResult("verified", None, "manual_restore_required"))
    assert main(args + ["setup", "run", "--plan-id", "p"]) == 2
    assert json.loads(capsys.readouterr().out)["next_action"] == "run_setup_recover"


def test_setup_recover_next_action(tmp_path, source_root, capsys, monkeypatch):
    from wechat_bridge.cli import main
    from wechat_bridge.setup import recovery
    cfg, args = _setup_cli(tmp_path, source_root, monkeypatch)
    monkeypatch.setattr(recovery, "recover_setup", lambda plan: recovery.RecoveryResult("recovered"))
    assert main(args + ["setup", "recover", "--plan-id", "p"]) == 0
    assert json.loads(capsys.readouterr().out)["next_action"] in {"ask_user_consent_for_setup", "wait_for_project_update", "install_requirements"}
    (cfg.state_dir / "keys.json").write_text("{}")
    assert main(args + ["setup", "recover", "--plan-id", "p"]) == 0
    assert json.loads(capsys.readouterr().out)["next_action"] in {"run_verify_keys", "install_requirements", "wait_for_project_update"}
    monkeypatch.setattr(recovery, "recover_setup", lambda plan: recovery.RecoveryResult("manual_restore_required"))
    assert main(args + ["setup", "recover", "--plan-id", "p"]) == 2
    assert json.loads(capsys.readouterr().out)["next_action"] == "run_setup_recover"
