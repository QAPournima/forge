import pytest

from cdo_agent import doctor


def _canary(tmp_path, guard=True):
    (tmp_path / "scripts").mkdir(parents=True)
    (tmp_path / "scripts" / "post_validation.py").write_text("x = 'APPROVED-POST'" if guard else "x = 1")
    (tmp_path / "Backend_Test" / "checks").mkdir(parents=True)
    return tmp_path


def test_canary_tools_ready(tmp_path):
    assert doctor.canary_tools(_canary(tmp_path)) == "post_validation.py with its approval guard, backend checks"


def test_canary_tools_without_the_guard_fail(tmp_path):
    with pytest.raises(RuntimeError, match="APPROVED-POST"):
        doctor.canary_tools(_canary(tmp_path, guard=False))


def test_canary_tools_missing_parts_fail(tmp_path):
    with pytest.raises(RuntimeError, match="post_validation.py"):
        doctor.canary_tools(tmp_path)
    root = _canary(tmp_path / "c")
    (root / "Backend_Test" / "checks").rmdir()
    with pytest.raises(RuntimeError, match="checks"):
        doctor.canary_tools(root)


def test_tasks_need_the_review_channel_and_the_check_template(tmp_path):
    assert doctor.tasks_ready(None, tmp_path).startswith("off: set person.review_channel_id")
    with pytest.raises(RuntimeError, match="verify_fix_live_template.py"):
        doctor.tasks_ready("C0REVIEW", tmp_path)
    (tmp_path / "templates").mkdir()
    (tmp_path / "templates" / "verify_fix_live_template.py").write_text("# template")
    assert doctor.tasks_ready("C0REVIEW", tmp_path).startswith("on:")


class _DocSlack:
    def __init__(self, error=None):
        self.error = error

    def channel_name(self, cid):
        if self.error:
            raise self.error
        return "qa-support"

    def history(self, cid, oldest, **kw):
        assert kw.get("limit") == 1
        return []


def test_channel_read_ok_when_the_bot_can_read_it():
    from cdo_agent.slack import SlackError
    assert doctor.channel_read_status(_DocSlack(), "qa-support", "C1") == ("OK", "bot reads #qa-support directly")


def test_channel_read_info_never_fail_when_the_bot_is_not_in_the_channel():
    from cdo_agent.slack import SlackError
    for code in ("not_in_channel", "channel_not_found", "missing_scope"):
        level, text = doctor.channel_read_status(_DocSlack(SlackError(f"conversations.info: {code}")), "qa-support", "C1")
        assert level == "INFO" and text == ("#qa-support: bot not in channel, using the claude.ai connector "
                                           "(invite the bot to read it for free)")
    level, text = doctor.channel_read_status(_DocSlack(RuntimeError("boom")), "x", "C1")
    assert level == "INFO" and "boom" in text


def test_switches_line_reads_both_switches_from_the_state(tmp_path):
    assert doctor.switches_line(tmp_path) == "Support: running, CDO: running"
    (tmp_path / "_meta.json").write_text('{"cdo_paused": true}')
    assert doctor.switches_line(tmp_path) == "Support: running, CDO: stopped"
    (tmp_path / "_meta.json").write_text('{"paused": true}')
    assert doctor.switches_line(tmp_path).startswith("Support: stopped")


def test_canary_tools_find_the_guard_in_the_package_behind_the_thin_script(tmp_path):
    # The canary's scripts/post_validation.py only puts src/ on the path; the guard lives in the package.
    root = _canary(tmp_path, guard=False)
    pkg = root / "src" / "frontend_test"
    pkg.mkdir(parents=True)
    (pkg / "post_validation.py").write_text("HEAD = 'APPROVED-POST'")
    (root / "scripts" / "post_validation.py").write_text("from frontend_test.post_validation import main")
    assert doctor.canary_tools(root) == "post_validation.py with its approval guard, backend checks"


def test_a_guarded_package_the_script_does_not_call_fails(tmp_path):
    root = _canary(tmp_path, guard=False)
    pkg = root / "src" / "frontend_test"
    pkg.mkdir(parents=True)
    (pkg / "post_validation.py").write_text("HEAD = 'APPROVED-POST'")
    with pytest.raises(RuntimeError, match="APPROVED-POST"):
        doctor.canary_tools(root)
