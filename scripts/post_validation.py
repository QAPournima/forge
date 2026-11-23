"""Draft (default) or post (--post) a validation run's Jira comment.

    .venv/bin/python scripts/post_validation.py <out>/results.json
    .venv/bin/python scripts/post_validation.py <out>/results.json --post

Thin entry point for src/frontend_test/post_validation.py -- the package
isn't installed into the venv, so this puts src/ on the path first (same
reason scripts/serve_history.py exists as a script).
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from frontend_test.post_validation import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
