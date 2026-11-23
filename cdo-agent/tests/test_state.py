from datetime import datetime, timezone

import pytest

from cdo_agent.state import AlreadyRunning, StateStore, TicketState

NOW = datetime(2026, 10, 6, 9, 0, tzinfo=timezone.utc)


def test_save_and_load_round_trip(tmp_path):
    store = StateStore(tmp_path / "state")
    st = TicketState("MES-1", source="slack")
    st.gate1 = {"channel": "D1", "ts": "1.0"}
    st.log("found", NOW)
    store.save(st)
    loaded = store.load("MES-1")
    assert loaded == st
    assert loaded.history[0] == {"at": "2026-10-06T09:00:00+00:00", "event": "found"}


def test_unknown_key_is_none_and_keys_lists_only_tickets(tmp_path):
    store = StateStore(tmp_path / "state")
    assert store.load("MES-9") is None
    store.save(TicketState("MES-2"))
    store.save(TicketState("MES-1"))
    store.write_meta({"last_run_at": "x"})
    assert store.keys() == ["MES-1", "MES-2"]
    assert store.read_meta() == {"last_run_at": "x"}


def test_meta_defaults_to_empty(tmp_path):
    assert StateStore(tmp_path / "state").read_meta() == {}


def test_second_lock_raises_already_running(tmp_path):
    store = StateStore(tmp_path / "state")
    with store.lock():
        with pytest.raises(AlreadyRunning):
            with StateStore(tmp_path / "state").lock():
                pass
    with store.lock():  # released after the first block
        pass


def test_exists_checks_the_file_without_reading_it(tmp_path):
    from cdo_agent.state import StateStore
    store = StateStore(tmp_path)
    assert not store.exists("MES-1")
    (store.dir("MES-1") / "state.json").write_text("{not json")
    assert store.exists("MES-1")


def test_task_field_round_trips_and_old_state_files_still_load(tmp_path):
    import json
    store = StateStore(tmp_path / "state")
    st = TicketState("T-20261007-1", source="task", step="task_new")
    st.task = {"ask": "could you do some manual tests?", "kind": None}
    store.save(st)
    assert store.load("T-20261007-1").task == st.task
    old = {"key": "MES-1", "step": "new"}  # written before ad-hoc tasks existed
    (store.dir("MES-1") / "state.json").write_text(json.dumps(old))
    assert store.load("MES-1").task == {}


def test_load_ignores_fields_this_code_does_not_know(tmp_path):
    import json
    store = StateStore(tmp_path / "state")
    store.save(TicketState("MES-1", step="classified"))
    path = tmp_path / "state" / "MES-1" / "state.json"
    data = json.loads(path.read_text())
    data["from_newer_code"] = {"x": 1}
    path.write_text(json.dumps(data))
    st = store.load("MES-1")
    assert st.key == "MES-1" and st.step == "classified" and not hasattr(st, "from_newer_code")


def test_repo_and_fix_default_empty_round_trip_and_old_files_load(tmp_path):
    import json
    store = StateStore(tmp_path / "state")
    assert TicketState("MES-1").repo == "" and TicketState("MES-1").fix == {}
    st = TicketState("MES-1", repo="hydra")
    st.fix = {"branch": "fix/MES-1/x", "mr": {"iid": 3}}
    store.save(st)
    assert store.load("MES-1").fix == st.fix and store.load("MES-1").repo == "hydra"
    (store.dir("MES-2") / "state.json").write_text(json.dumps({"key": "MES-2", "step": "new"}))
    assert store.load("MES-2").repo == "" and store.load("MES-2").fix == {}
