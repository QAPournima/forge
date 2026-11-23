"""check_source: the safety checks every generated scenario file must pass before it is written."""

import pytest

from ticket_ci import generator

GOOD = '''"""S1 Quick reply emoji is rejected"""
import os

from frontend_test.scenarios.ai_check import check, expect


def scenario(page) -> None:
    page.goto("https://example.test")
    check("error toast is shown")
    expect(page.get_by_text("Not allowed")).to_be_visible()
'''


def errs(src, context=""):
    return generator.check_source(src, context)


def with_line(line):
    return GOOD + line + "\n"


def test_a_good_file_passes():
    assert errs(GOOD) == []


def test_syntax_error():
    assert errs("def scenario(page:\n")[0].startswith("syntax error")


@pytest.mark.parametrize("line,needle", [
    ("import subprocess", "import not allowed: subprocess"),
    ("import shutil", "import not allowed: shutil"),
    ("import requests", "import not allowed: requests"),
    ("import urllib.request", "import not allowed: urllib.request"),
    ("from urllib.parse import quote", "import not allowed: urllib.parse"),
    ("import http.client", "import not allowed: http.client"),
    ("import socket", "import not allowed: socket"),
    ("from ticket_ci import planner", "import not allowed: ticket_ci"),
    ("from . import x", "relative import"),
    ("from os import *", "star import"),
    ("os.system('ls')", "forbidden call: os.system"),
    ("os.remove('x')", "forbidden call: os.remove"),
    ("eval('1')", "forbidden call: eval"),
    ("exec('1')", "forbidden call: exec"),
    ("__import__('os')", "forbidden call: __import__"),
    ("open('/tmp/x', 'w')", "open()"),
    ("open('x')", "open()"),
    ("Path('x').write_text('y')", ".write_text() outside CANARY_OUT_DIR"),
    ("X = 'tester@example.com'", "literal email"),
    ("X = '+15550001010'", "literal phone"),
    ("X = '+44 20 7946 0958'", "literal phone"),
    ("X = 'Bearer abcdefgh12345678'", "literal token"),
    ("X = 'glpat-abcdefgh12345678'", "literal token"),
    ("X = 'A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7'", "literal token"),
    ("X = 'MES-99901'", "real ticket key MES-99901"),
    ("# see ABC-12 for details", "real ticket key ABC-12"),
])
def test_rejects(line, needle):
    e = errs(with_line(line))
    assert any(needle in x for x in e), e


@pytest.mark.parametrize("line", [
    "import os as o\no.system('ls')",
    "from os import system as s\ns('ls')",
    "import os\nf = os.system\nf('ls')",
    "import os\nos.popen('ls')",
    "import os\nos.execl('/bin/sh', 'sh')",
    "import os\nos.rename('a', 'b')",
    "__builtins__.__import__('subprocess')",
    "x = __import__",
    "import importlib",
    "getattr(os, NAME)('ls')",
    "getattr(os, 'system')('ls')",
    "globals()['x']",
    "compile('1', 'f', 'exec')",
    "().__class__.__subclasses__()",
    "f = lambda: 0\nf.__globals__",
    "o = open\no('/tmp/x', 'w')",
])
def test_rejects_aliases_and_builtin_tricks(line):
    assert errs(with_line(line)), line


def test_plain_dunders_and_regex_compile_are_fine():
    assert errs(with_line("import re\nP = re.compile('a')\nprint(__name__)")) == []


# ---- environment: only CANARY_* and TD_* names, read by a literal name

@pytest.mark.parametrize("line", [
    "X = os.environ['TD_X_EMAIL']",
    "X = os.environ.get('TD_X_EMAIL')",
    "X = os.environ.get('CANARY_STAGE', 'staging')",
    "X = os.getenv('CANARY_BASE_URL')",
])
def test_env_names_with_the_allowed_prefix_are_fine(line):
    assert errs(with_line(line)) == []


@pytest.mark.parametrize("line", [
    "X = os.environ['SECRET']",
    "X = os.environ.get('QA_LLM_API_KEY')",
    "X = os.getenv('ANTHROPIC_API_KEY')",
    "X = os.environ[NAME]",
    "X = os.getenv(NAME)",
    "X = dict(os.environ)",
    "X = list(os.environ.items())",
    "from os import environ\nX = environ['SECRET']",
    "X = os.environ.get()",
    "G = os.getenv\nX = G('SECRET')",
])
def test_other_env_reads_are_rejected(line):
    assert any("env" in x for x in errs(with_line(line))), line


def test_a_computed_env_name_is_rejected():
    assert any("computed" in x for x in errs(with_line("X = os.environ['TD_' + NAME]")))


# ---- open(): only under CANARY_OUT_DIR

@pytest.mark.parametrize("line", [
    "OUT_DIR = os.environ['CANARY_OUT_DIR']\nf = open(os.path.join(OUT_DIR, 'a.txt'), 'w')",
    "OUT_DIR = os.environ['CANARY_OUT_DIR']\nPath(OUT_DIR, 'a.txt').write_text('y')",
    "OUT_DIR = os.environ['CANARY_OUT_DIR']\nopen(f'{OUT_DIR}/a.txt')",
    "open(os.path.join(os.environ['CANARY_OUT_DIR'], 'a.txt'), 'w')",
    "from pathlib import Path\nopen(Path(os.environ['CANARY_OUT_DIR']) / 'a.txt', 'w')",
])
def test_writes_under_the_out_dir_are_fine(line):
    assert errs(with_line(line)) == [], line


@pytest.mark.parametrize("line", [
    "OUT_DIR = os.environ['CANARY_OUT_DIR']\nopen(OUT_DIR + '/../../x', 'w')",
    "OUT_DIR = os.environ['CANARY_OUT_DIR']\nopen(os.path.join(OUT_DIR, '..', 'x'), 'w')",
    "OUT_DIR = os.environ['CANARY_OUT_DIR']\nopen(os.path.join(OUT_DIR, '/etc/x'), 'w')",
    "OUT_DIR = os.environ['CANARY_OUT_DIR']\nopen(NAME)",
    "OUT_DIR = '/etc'\nopen(OUT_DIR + '/x', 'w')",
    "open(os.environ.get('CANARY_OUT_DIR', '/etc') + '/x', 'w')",
])
def test_open_outside_the_out_dir_is_rejected(line):
    assert any("OUT_DIR" in x for x in errs(with_line(line))), line


@pytest.mark.parametrize("line", [
    "from pathlib import Path\nOUT_DIR = os.environ['CANARY_OUT_DIR']\n(Path(OUT_DIR) / 'env').symlink_to('/proc/self/environ')",
    "from pathlib import Path\nOUT_DIR = os.environ['CANARY_OUT_DIR']\n(Path(OUT_DIR) / 'env').hardlink_to('/etc/passwd')",
])
def test_links_are_rejected_even_under_the_out_dir(line):
    assert any("link" in x for x in errs(with_line(line))), line


# ---- destructive HTTP

@pytest.mark.parametrize("line", [
    "page.request.delete(f'{URL}/{TID}')",
    "context.request.put(f'{URL}/1')",
    "api_request_context.patch(URL)",
    "page.request.fetch(URL, method='DELETE')",
    "foo.bar.delete(URL)",
])
def test_destructive_http_is_rejected(line):
    assert any("destructive HTTP" in x for x in errs(with_line(line))), line


def test_a_request_context_is_rejected_even_for_objects_the_scenario_created():
    src = with_line("r = page.request.post(URL, data={})\ntid = r.json()['id']\npage.request.delete(f'{URL}/{tid}')")
    assert any("drive the UI only" in x for x in errs(src))


# ---- imports resolve in this repo

@pytest.mark.parametrize("imp", [
    "from frontend_test.scenarios.nope import x",
    "import frontend_test.scenarios.nope",
    "from frontend_test.scenarios.assertions import not_a_function_here",
])
def test_a_guessed_import_path_is_rejected(imp):
    assert any("guessed import path" in x for x in errs(with_line(imp))), imp


def test_a_real_helper_import_is_accepted():
    assert errs(with_line("from frontend_test.scenarios.dismissals import click_dismissing_modals")) == []


def test_ticket_ci_testdata_is_not_importable():
    assert any("import not allowed: ticket_ci.testdata" in x for x in errs(with_line("from ticket_ci.testdata import value")))
    assert any("import not allowed: ticket_ci.testdata" in x for x in errs(with_line("import ticket_ci.testdata")))


def test_try_except_around_an_import_is_rejected():
    assert any("try/except around an import" in x for x in errs(with_line("try:\n    import json\nexcept ImportError:\n    pass")))


# ---- test ids must be shown to the model

def test_testid_not_in_the_context_is_rejected():
    src = with_line("SEL = '[data-testid=\"made-up\"]'")
    e = errs(src, context="nothing relevant")
    assert any("made-up" in x and "not in the code shown" in x for x in e)


def test_testid_the_context_shows_is_accepted():
    src = with_line("SEL = '[data-test=\"real-id\"]'")
    assert errs(src, context="page.locator('[data-test=\"real-id\"]')") == []


# ---- token rule keeps readable names

@pytest.mark.parametrize("name", [
    "TEMPLATE_BUTTON_CONTAINS_EMOJI_400",
    "messaging_400_TemplateIsNotValid_key",
    "template-button-emoji-not-allowed-error-toast-1",
])
def test_readable_names_are_not_tokens(name):
    assert errs(with_line(f"X = '{name}'")) == []


@pytest.mark.parametrize("secret", [
    "a8f3K2m9Qx7Lp4Zr1Tv6Wn0Yb5Hc3Jd8Ge2Uk7So",
    "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
])
def test_random_long_strings_are_tokens(secret):
    assert any("literal token" in x for x in errs(with_line(f"X = '{secret}'")))


# ---- module re-exports and the os allow-list

@pytest.mark.parametrize("line", [
    "import glob\nglob.os.system('id')",
    "import pathlib\npathlib.os.system('id')",
    "import uuid\nuuid.os.system('id')",
    "import dataclasses\ndataclasses.sys.exit(1)",
    "X = os.path.os.environ['GITLAB_TOKEN']",
    "X = os.path.os.getenv('GITLAB_TOKEN')",
    "import re\nre.sys.modules",
    "import json\njson.codecs.open('x', 'w')",
    "import glob\nglob.os.listdir('.')",
    "from glob import os as o\no.system('id')",
    "from glob import os",
    "getattr(glob, 'os')",
])
def test_module_reexports_are_rejected(line):
    assert any("re-exported module" in x or "not allowed" in x for x in errs(with_line(line))), line


@pytest.mark.parametrize("line", [
    "os.mkdir('x')", "os.makedirs('x')", "os.utime('x')", "os.dup2(1, 2)", "os._exit(0)", "os.listdir('.')",
    "os.walk('.')", "os.scandir('.')", "os.remove('x')", "os.rmdir('x')", "os.kill(1, 9)", "os.getpid()",
    "from os import listdir",
    "x = os\nx.system('id')",
    "f = print\nf(os)",
])
def test_only_environment_and_path_helpers_of_os_are_allowed(line):
    assert any("os" in x and "not allowed" in x for x in errs(with_line(line))), line


@pytest.mark.parametrize("line", [
    "X = os.path.join('a', 'b')", "X = os.path.exists('a')", "X = os.environ['CANARY_X']", "X = os.getenv('TD_X_EMAIL')",
    "from os import path\nX = path.join('a')",
])
def test_environment_and_path_helpers_of_os_are_fine(line):
    assert errs(with_line(line)) == [], line


# ---- UI only: no direct API calls

@pytest.mark.parametrize("line", [
    "page.request.get('https://x.test/api')",
    "page.context.request.post('https://x.test/api')",
    "context.request.get('u')",
    "r = page.request",
    "page.evaluate(\"fetch('/api')\")",
    "page.evaluate('() => new XMLHttpRequest()')",
    "page.evaluate_handle(\"navigator.sendBeacon('/x')\")",
    "page.add_init_script('new WebSocket(\"wss://x\")')",
    "page.route('**/api', lambda r: r.fulfill(body='fetch'))",
    "page.evaluate(\"import('/x.js')\")",
    "page.evaluate(\"() => fetch('/a')\", None)",
    "Q = 'mutation { deleteTemplate(id: 1) { id } }'",
    "Q = 'a Mutation b'",
])
def test_direct_api_calls_are_rejected(line):
    assert any("drive the UI only" in x for x in errs(with_line(line))), line


@pytest.mark.parametrize("call", [
    "page.evaluate('() => 1')", "page.evaluate(S)", "page.evaluate_handle('1')", "page.locator('a').evaluate('e => e')",
    "page.eval_on_selector('a', 'e => e')", "page.eval_on_selector_all('a', 'e => e')", "page.add_init_script('1')",
    "page.add_script_tag(content='1')", "page.expose_function('f', g)", "page.expose_binding('f', g)",
    "page.route('**/x', lambda r: r.continue_())", "page.route_from_har('x.har')", "page.set_extra_http_headers({})",
    "getattr(page, 'evaluate')('1')",
])
def test_page_scripts_and_routing_are_rejected(call):
    assert any("no page scripts or network routing" in x for x in errs(with_line(call))), call


@pytest.mark.parametrize("line", [
    "f = page.evaluate\nf('1')",
    "fns = [page.route]",
    "x = page.context.add_init_script",
    "g = page.locator('a').eval_on_selector_all",
    "h = page.set_extra_http_headers\nh({})",
])
def test_page_script_attributes_are_rejected_on_any_access(line):
    assert any("no page scripts or network routing" in x for x in errs(with_line(line))), line


@pytest.mark.parametrize("line", [
    "Path('/etc/passwd').read_text()",
    "Path('x').read_bytes()",
    "Path('x').open()",
    "OUT_DIR = os.environ['CANARY_OUT_DIR']\nPath(OUT_DIR, 'a.txt').read_text()",
])
def test_path_reads_are_gated_like_open(line):
    e = errs(with_line("from pathlib import Path\n" + line))
    assert (e == []) == ("OUT_DIR" in line), (line, e)


@pytest.mark.parametrize("line", [
    "import sys\nx = sys",
    "import subprocess\nf(subprocess)",
    "import io\nx = [io]",
    "import codecs\nx = codecs",
    "import importlib\nx = importlib",
    "import sys as s\nx = s",
])
def test_bare_use_of_a_module_is_rejected(line):
    assert any("bare use of module" in x for x in errs(with_line(line))), line


# ---- docstring starts with the row id

def test_a_missing_docstring_is_rejected():
    src = GOOD.replace('"""S1 Quick reply emoji is rejected"""\n', "")
    assert any("docstring" in x for x in errs(src))
    assert any("docstring" in x for x in generator.check_source(src, "", row_id="S1"))


def test_the_docstring_must_begin_with_the_row_id():
    assert generator.check_source(GOOD, "", row_id="S1") == []
    assert any("S-03" in x for x in generator.check_source(GOOD, "", row_id="S-03"))


def test_a_docstring_after_other_statements_does_not_count():
    src = GOOD.replace('"""S1 Quick reply emoji is rejected"""\n', 'X = 1\n"""S1 late"""\n')
    assert any("docstring" in x for x in generator.check_source(src, "", row_id="S1"))


# ---- check(...) placement

def _body(lines):
    return GOOD.split("def scenario")[0] + "def scenario(page) -> None:\n" + "".join(f"    {x}\n" for x in lines)


@pytest.mark.parametrize("lines", [
    ["if page:", "    check('x')", "expect(page.get_by_text('a')).to_be_visible()"],
    ["try:", "    check('x')", "finally:", "    pass", "expect(page.get_by_text('a')).to_be_visible()"],
    ["for _ in range(1):", "    check('x')", "expect(page.get_by_text('a')).to_be_visible()"],
    ["return", "check('x')", "expect(page.get_by_text('a')).to_be_visible()"],
    ["check('x')"],
    ["x = check('x')", "expect(page.get_by_text('a')).to_be_visible()"],
    ["expect(page.get_by_text('a')).to_be_visible()", "check('x')"],
])
def test_check_must_be_a_top_level_statement_before_the_final_assertion(lines):
    assert any("top-level" in x or "last" in x or "return" in x for x in errs(_body(lines))), lines


def test_check_in_the_right_place_passes():
    assert errs(_body(["page.goto('https://example.test')", "check('x')", "expect(page.get_by_text('a')).to_be_visible()"])) == []


@pytest.mark.parametrize("lines", [
    ["check('x')", "return"],
    ["check('x')", "pass"],
    ["check('x')", "pass", "return"],
    ["check('x')", "'done'", "return"],
    ["check('x')", "if page:", "    return"],
    ["check('x')", "expect(page.get_by_text('a')).to_be_visible()", "return"],
])
def test_check_must_be_followed_by_a_real_assertion_and_no_return(lines):
    assert any("after check" in x for x in errs(_body(lines))), lines


def test_check_followed_by_an_assertion_passes():
    assert errs(_body(["check('x')", "expect(page.get_by_text('a')).to_be_visible()"])) == []


# ---- reaching secrets through frames and private attributes

@pytest.mark.parametrize("line", [
    "sys._getframe().f_globals['os'].environ",
    "X = sys._getframe(0)",
    "X = page._impl_obj",
    "X = (lambda: 1).__code__",
    "X = sys.exc_info()[2].tb_frame",
    "X = sys.settrace(None)",
    "X = sys.setprofile(None)",
    "X = page.f_globals",
    "X = page.gi_frame.f_back",
    "X = page.f_code.co_consts",
])
def test_frame_and_private_attribute_reach_is_rejected(line):
    assert errs(with_line(line)), line


def test_public_attributes_and_allowed_dunders_still_pass():
    assert errs(with_line("X = __name__ + scenario.__doc__ + str(page.url)")) == []


@pytest.mark.parametrize("line", [
    "X = page.context.cookies()",
    "page.context.add_cookies([])",
    "page.context.clear_cookies()",
    "X = page.context.storage_state()",
    "page.context.unroute('**/*')",
    "page.context.route('**/*', lambda r: r.continue_())",
    "page.route('**/*', lambda r: r.continue_())",
    "page.context.expose_function('f', print)",
    "page.context.set_extra_http_headers({})",
    "X = page.context.request",
    "X = getattr(page.context, 'cookies')",
])
def test_cookie_storage_and_routing_reach_is_rejected(line):
    assert errs(with_line(line)), line


def test_plain_page_context_use_is_still_allowed():
    assert errs(with_line("X = page.context.pages")) == []


# ---- password env reads only inside .fill(...)

def test_a_password_may_only_be_an_argument_of_fill():
    ok = with_line("page.get_by_label('Password').fill(os.environ['TD_X_PASSWORD'])")
    assert errs(ok) == []
    assert errs(with_line("page.get_by_label('Password').fill(os.getenv('TD_X_PASSWORD'))")) == []


@pytest.mark.parametrize("line", [
    "pw = os.environ['TD_X_PASSWORD']",
    "print(os.environ['TD_X_PASSWORD'])",
    "X = os.environ.get('TD_X_PASSWORD')",
    "page.get_by_label('Password').fill(os.environ['TD_X_PASSWORD'] + 'a')",
    "page.evaluate('x', os.environ['TD_X_PASSWORD'])",
    "page.get_by_label('P').type(os.environ['TD_X_PASSWORD'])",
])
def test_other_password_reads_are_rejected(line):
    assert any("password" in x for x in errs(with_line(line))), line


# ---- env writes

@pytest.mark.parametrize("line", [
    "os.environ['CANARY_X'] = 'y'",
    "os.environ['CANARY_X'] += 'y'",
    "os.environ.update({'CANARY_X': 'y'})",
    "os.environ.setdefault('CANARY_X', 'y')",
    "os.environ.pop('CANARY_X')",
    "os.environ.clear()",
    "del os.environ['CANARY_X']",
    "os.putenv('CANARY_X', 'y')",
])
def test_env_writes_are_rejected(line):
    assert any("environment" in x and "read" in x or "putenv" in x for x in errs(with_line(line))), line


# ---- shape: scenario(page) and check(

def test_a_file_without_scenario_is_rejected():
    src = GOOD.replace("def scenario(page) -> None:", "def run(page) -> None:")
    assert any("scenario(page)" in x for x in errs(src))


def test_scenario_must_take_exactly_page():
    src = GOOD.replace("def scenario(page) -> None:", "def scenario(page, extra) -> None:")
    assert any("scenario(page)" in x for x in errs(src))


def test_an_async_scenario_is_rejected():
    assert any("scenario(page)" in x for x in errs(GOOD.replace("def scenario", "async def scenario")))


def test_a_file_without_check_is_rejected():
    src = GOOD.replace('    check("error toast is shown")\n', "")
    assert any("check(" in x for x in errs(src))


def test_check_must_be_the_ai_check_helper():
    src = GOOD.replace("from frontend_test.scenarios.ai_check import check, expect", "from frontend_test.scenarios.ai_check import expect\n\ndef check(label):\n    pass")
    assert any("check(" in x for x in errs(src))


def test_a_second_public_function_is_rejected_but_private_helpers_are_fine():
    assert any("one public function" in x for x in errs(with_line("def other(page):\n    pass")))
    assert errs(with_line("def _helper(page):\n    pass")) == []


def test_check_via_module_alias_counts():
    src = GOOD.replace("from frontend_test.scenarios.ai_check import check, expect",
                       "from frontend_test.scenarios import ai_check\nfrom frontend_test.scenarios.ai_check import expect").replace('    check("', '    ai_check.check("')
    assert errs(src) == []


def test_playwright_expect_import_is_rejected():
    src = GOOD.replace("import check, expect", "import check").replace(
        "import os\n", "import os\n\nfrom playwright.sync_api import expect\n", 1)
    assert any("expect" in e for e in errs(src))


@pytest.mark.parametrize("line", [
    "import time\ntime.sleep(5)",
    "from time import sleep\nsleep(5)",
    "while True:\n    pass",
])
def test_sleep_and_while_loops_are_rejected(line):
    assert any("wait with locators and expect instead" in x for x in errs(with_line(line))), line


@pytest.mark.parametrize("line", ["page.wait_for_timeout(5000)", "page.wait_for_function('1')"])
def test_fixed_waits_are_rejected(line):
    assert any("no fixed waits" in x for x in errs(with_line(line))), line


@pytest.mark.parametrize("body", [
    "(Path(os.environ['CANARY_OUT_DIR']) / 'plan.json').write_text('{}')",
    "open(os.environ['CANARY_OUT_DIR'] + '/cost.json', 'w')",
    "p = Path(os.environ['CANARY_OUT_DIR']) / 'x.json'\n    p.write_text('{}')",
    "OUT_DIR = Path(os.environ['CANARY_OUT_DIR'])\n    (OUT_DIR / 'ai_results.json').write_bytes(b'[]')",
])
def test_writing_a_json_file_is_rejected_even_under_the_out_dir(body):
    src = f'"""S-01 t"""\nimport os\nfrom pathlib import Path\n\n\ndef scenario(page):\n    {body}\n'
    assert "writing a .json file is not allowed" in generator.check_source(src, row_id="S-01")


def test_writing_a_png_under_the_out_dir_is_still_allowed():
    src = '"""S-01 t"""\nimport os\nfrom pathlib import Path\n\n\ndef scenario(page):\n    (Path(os.environ["CANARY_OUT_DIR"]) / "x.png").write_bytes(b"")\n'
    assert not any("json" in e for e in generator.check_source(src, row_id="S-01"))


# ---- Qodo: frontend_test allow-list and network re-exports

@pytest.mark.parametrize("imp", [
    "from frontend_test.jira_client import requests",
    "import frontend_test.jira_client",
    "from frontend_test import jira_client",
    "from frontend_test.runner import launch_browser",
    "import frontend_test",
])
def test_frontend_test_imports_outside_the_allow_list_are_rejected(imp):
    assert errs(with_line(imp)), imp


@pytest.mark.parametrize("imp", [
    "import frontend_test.scenarios.dismissals",
    "from frontend_test.scenarios import navigation",
    "from frontend_test.scenarios.navigation import click_dismissing_modals",
])
def test_frontend_test_allow_list_modules_are_accepted(imp):
    assert errs(with_line(imp)) == [], imp


@pytest.mark.parametrize("line", [
    "x = navigation.requests.get('http://x.test')",
    "navigation.urllib3.PoolManager()",
    "navigation.httpx.get('http://x.test')",
    "navigation.socket.create_connection(('x.test', 80))",
    "navigation.urlopen('http://x.test')",
])
def test_network_modules_reached_as_attributes_are_rejected(line):
    assert any("network" in x for x in errs(with_line(line))), line


# ---- Qodo: OUT_DIR names must be exactly the env read and never reassigned

@pytest.mark.parametrize("line", [
    "CANARY_OUT_DIR = '/etc'\nPath(CANARY_OUT_DIR, 'a').write_text('y')",
    "Path(CANARY_OUT_DIR, 'a').write_text('y')",
    "OUT_DIR = os.environ['CANARY_OUT_DIR']\nOUT_DIR += '/../x'\nopen(OUT_DIR, 'w')",
    "OUT_DIR = os.environ['CANARY_OUT_DIR']\nOUT_DIR: str = '/etc'\nopen(OUT_DIR, 'w')",
    "OUT_DIR = os.environ['CANARY_OUT_DIR']\nfor OUT_DIR in ['/etc']:\n    open(OUT_DIR, 'w')",
    "OUT_DIR = os.environ['CANARY_OUT_DIR']\n(OUT_DIR := '/etc')\nopen(OUT_DIR, 'w')",
    "OUT_DIR, X = os.environ['CANARY_OUT_DIR'], 1\nOUT_DIR, X = '/etc', 2\nopen(OUT_DIR, 'w')",
])
def test_out_dir_names_that_are_not_provably_the_env_read_are_rejected(line):
    assert any("OUT_DIR" in x for x in errs(with_line(line))), line
