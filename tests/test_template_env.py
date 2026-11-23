"""The live-check template reads its target from CANARY_* variables, so the same script reruns on preview/staging."""
import re
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parents[1] / "templates" / "verify_fix_live_template.py"


def _constants_block():
    text = TEMPLATE.read_text()
    return text[text.index("# --- TODO"):text.index("# ------------------------------------------------------------")]


def test_target_constants_come_from_the_environment_with_defaults():
    block = _constants_block()
    for var in ("CANARY_STAGE", "CANARY_BASE_URL", "CANARY_MR_URL", "CANARY_BUILD", "CANARY_OUT_DIR"):
        assert f'os.environ.get("{var}"' in block, var
    assert re.search(r'STAGE = os\.environ\.get\("CANARY_STAGE", "local"\)', block)
    assert 'BASE_URL = os.environ.get("CANARY_BASE_URL", "http://localhost:3006")' in block
