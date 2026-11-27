"""Local preview server for history/ -- python -m http.server (stdlib) never
implements HTTP Range requests (confirmed 2026-09-23: it returns 200 with
the full body even when a Range header is sent, no Accept-Ranges header at
all). Chrome's <video> controls treat a resource served that way as a
non-seekable/live stream: dragging the scrub bar snaps back to 0, and the
native "..." menu hides the playback-speed option -- even though the file
itself, and the report's own diagnosis of it, are both fine (opening the
report via file:// already seeks correctly, since local file reads are
always Range-capable).

This is only needed for browsing the overview over http://127.0.0.1 for
convenience. It is not needed to view a downloaded report -- double-
clicking report.html (or download.zip's contents) after unzipping opens it
via file://, which already works.

Usage: .venv/bin/python scripts/serve_history.py [port] [history_dir]
Defaults: port 18901, history_dir "history" (relative to repo root).
"""

import http.server
import os
import re
import sys


def parse_byte_range(range_header: str, size: int) -> tuple[int, int] | None:
    """Parses a single-range HTTP Range header value (e.g. "bytes=0-499",
    "bytes=500-", "bytes=-500") against a resource of `size` bytes. Returns
    (start, end) inclusive, or None if the header is malformed or the range
    is unsatisfiable (a start past EOF, or start > end) -- callers should
    respond 416 in that case, per RFC 7233.

    Confirmed real (2026-09-23, matches a Qodo review finding): the
    previous version treated a missing start (a SUFFIX range, e.g.
    "bytes=-500" for "the last 500 bytes") as start=0 instead of size-500,
    and never checked for an unsatisfiable range before unconditionally
    emitting 206 -- serving wrong bytes with a claimed-correct
    Content-Range instead of either the requested tail or a valid 416.
    """
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip())
    if not match or (not match.group(1) and not match.group(2)):
        return None

    if match.group(1):
        start = int(match.group(1))
        end = int(match.group(2)) if match.group(2) else size - 1
    else:
        # Suffix range ("bytes=-N"): the last N bytes of the resource.
        suffix_length = int(match.group(2))
        start = max(0, size - suffix_length)
        end = size - 1

    end = min(end, size - 1)
    if start > end or start >= size:  # a 0-length suffix range (start=size, end=size-1) lands here too
        return None
    return start, end


class RangeRequestHandler(http.server.SimpleHTTPRequestHandler):
    def send_head(self):
        path = self.translate_path(self.path)
        if not os.path.isfile(path):
            return super().send_head()

        size = os.path.getsize(path)
        content_type = self.guess_type(path)
        range_header = self.headers.get("Range")

        if not range_header:
            self.send_response(200)
            self.send_header("Content-type", content_type)
            self.send_header("Content-Length", str(size))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            return open(path, "rb")

        parsed = parse_byte_range(range_header, size)
        if parsed is None:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.end_headers()
            return None
        start, end = parsed

        f = open(path, "rb")
        f.seek(start)
        self._range = (start, end)
        self.send_response(206)
        self.send_header("Content-type", content_type)
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        return f

    def copyfile(self, source, outputfile):
        if not hasattr(self, "_range"):
            return super().copyfile(source, outputfile)
        start, end = self._range
        remaining = end - start + 1
        while remaining > 0:
            chunk = source.read(min(65536, remaining))
            if not chunk:
                break
            outputfile.write(chunk)
            remaining -= len(chunk)


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 18901
    history_dir = sys.argv[2] if len(sys.argv) > 2 else "history"
    os.chdir(history_dir)
    http.server.test(HandlerClass=RangeRequestHandler, port=port, bind="127.0.0.1")


if __name__ == "__main__":
    main()
