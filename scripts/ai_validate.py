"""Run the AI validate flow locally (what the CDO agent's frontend check calls).

    .venv/bin/python scripts/ai_validate.py [--ref <ticket or MR link> --out <dir> --base-url URL --dry-plan]

With no arguments it reads CANARY_MR_URL and CANARY_OUT_DIR.
Exit code: 0 for PASSED or PARTIAL, 1 for FAILED, a crashed stage or a run blocked before it began (results.json is still written). Puts src/ on the path first (same reason as post_validation.py).
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from ticket_ci.ai_validate import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
