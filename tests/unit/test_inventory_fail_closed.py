"""inventory.json holds the IDs saved keys are bound to: a missing or damaged file is refused, never replaced."""
import json
import os

import pytest

from wechat_bridge.core.config import create_config, read_private_json, write_private_json
from wechat_bridge.core.errors import BridgeError
from wechat_bridge.source.discovery import discover


def discovered(tmp_path, source_root):
    cfg = create_config(tmp_path / "state", source_root)
    return cfg, discover(cfg)


def test_first_discover_creates_the_registry(tmp_path, source_root):
    cfg, inventory = discovered(tmp_path, source_root)
    assert read_private_json(cfg.state_dir / "inventory.json")["account_id"] == inventory.account_id


def test_a_repeat_discover_keeps_every_id(tmp_path, source_root):
    cfg, first = discovered(tmp_path, source_root)
    again = discover(cfg)
    assert again.account_id == first.account_id
    assert [d.database_id for d in again.databases] == [d.database_id for d in first.databases]


def test_a_missing_registry_with_saved_keys_is_refused_and_nothing_is_written(tmp_path, source_root):
    cfg, _ = discovered(tmp_path, source_root)
    write_private_json(cfg.state_dir / "keys.json", {"version": 1, "entries": []})
    (cfg.state_dir / "inventory.json").unlink()
    with pytest.raises(BridgeError) as raised:
        discover(cfg)
    assert raised.value.code == "inventory_missing"
    assert not (cfg.state_dir / "inventory.json").exists()


@pytest.mark.parametrize("name", ["keys.json", "master_secrets.json", "identity.json"])
def test_any_account_bound_file_blocks_a_new_account_id(tmp_path, source_root, name):
    cfg, _ = discovered(tmp_path, source_root)
    write_private_json(cfg.state_dir / name, {"version": 1})
    (cfg.state_dir / "inventory.json").unlink()
    with pytest.raises(BridgeError, match="inventory_missing"):
        discover(cfg)
    assert not (cfg.state_dir / "inventory.json").exists()


def test_a_keys_symlink_also_counts_as_saved_keys(tmp_path, source_root):
    cfg, _ = discovered(tmp_path, source_root)
    (cfg.state_dir / "inventory.json").unlink()
    os.symlink(tmp_path / "elsewhere.json", cfg.state_dir / "keys.json")
    with pytest.raises(BridgeError, match="inventory_missing"):
        discover(cfg)


@pytest.mark.parametrize("damage", [
    lambda r: "not a json object",
    lambda r: r | {"version": 2},
    lambda r: {k: v for k, v in r.items() if k != "account_id"},
    lambda r: r | {"account_id": "not-a-uuid"},
    lambda r: r | {"databases": []},
    lambda r: r | {"databases": {"contact/contact.db": {"salt_hex": "00" * 16, "file_identity": [1, 2]}}},
    lambda r: r | {"databases": {"contact/contact.db": {"database_id": "x", "salt_hex": "zz", "file_identity": [1, 2]}}},
    lambda r: r | {"databases": {"contact/contact.db": {"database_id": "x", "salt_hex": "00" * 16, "file_identity": [1]}}},
    lambda r: r | {"databases": {"contact/contact.db": {"database_id": "x", "salt_hex": "00" * 16,
                                                         "file_identity": [1, "2"]}}},
    lambda r: r | {"databases": {"contact/contact.db": {"database_id": "x", "salt_hex": "00" * 16,
                                                         "file_identity": [1, 2], "replaced": "yes"}}},
])
def test_a_damaged_registry_is_refused_and_left_alone(tmp_path, source_root, damage):
    cfg, _ = discovered(tmp_path, source_root)
    path = cfg.state_dir / "inventory.json"
    damaged = damage(read_private_json(path))
    path.write_text(json.dumps(damaged))
    before = path.read_bytes()
    with pytest.raises(BridgeError) as raised:
        discover(cfg)
    assert raised.value.code == "invalid_inventory"
    assert path.read_bytes() == before


def test_a_registry_that_is_not_json_is_refused(tmp_path, source_root):
    cfg, _ = discovered(tmp_path, source_root)
    (cfg.state_dir / "inventory.json").write_text("{truncated")
    with pytest.raises(BridgeError, match="invalid_inventory"):
        discover(cfg)


def test_a_registry_with_loose_permissions_keeps_its_own_code(tmp_path, source_root):
    cfg, _ = discovered(tmp_path, source_root)
    os.chmod(cfg.state_dir / "inventory.json", 0o644)
    with pytest.raises(BridgeError, match="private_permissions"):
        discover(cfg)


def test_a_registry_without_the_replaced_field_still_loads(tmp_path, source_root):
    """Rows written before a rotation carry no replaced field; they stay valid."""
    cfg, first = discovered(tmp_path, source_root)
    path = cfg.state_dir / "inventory.json"
    registry = read_private_json(path)
    for row in registry["databases"].values():
        row.pop("replaced", None)
    write_private_json(path, registry)
    assert discover(cfg).account_id == first.account_id


def test_the_cli_reports_the_code_and_a_stop(tmp_path, source_root, capsys):
    from wechat_bridge.cli import main
    cfg, _ = discovered(tmp_path, source_root)
    write_private_json(cfg.state_dir / "keys.json", {"version": 1, "entries": []})
    (cfg.state_dir / "inventory.json").unlink()
    assert main(["--state-dir", str(cfg.state_dir), "verify-keys"]) == 2
    assert json.loads(capsys.readouterr().out) == {"error": "inventory_missing", "next_action": "stop_and_report"}
