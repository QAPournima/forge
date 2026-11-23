"""Download a Jira ticket's attachments before investigating it (read-only).

    .venv/bin/python scripts/fetch_jira_attachments.py MES-1234 [out_dir]

Thin entry point for src/frontend_test/jira_attachments.py, like scripts/post_validation.py.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))

from frontend_test.jira_attachments import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
