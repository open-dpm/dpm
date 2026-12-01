#!/usr/bin/python3
"""Private child-process credential response; never run as an interactive probe."""

import os
import re
import sys
from urllib.parse import urlsplit

prompt = sys.argv[1] if len(sys.argv) == 2 else ""
match = re.fullmatch(r"(Username|Password) for '([^'\r\n]+)': ?", prompt)
if match is None:
    raise SystemExit(1)
try:
    expected = urlsplit(os.environ["DPM_GIT_ORIGIN"])
    requested = urlsplit(match[2])
    expected_port = expected.port or (443 if expected.scheme == "https" else 80)
    requested_port = requested.port or (443 if requested.scheme == "https" else 80)
    if (expected.scheme not in {"http", "https"} or requested.scheme != expected.scheme
            or requested.hostname != expected.hostname or requested_port != expected_port
            or requested.password is not None or requested.query or requested.fragment
            or requested.path not in {"", "/", expected.path}
            or requested.username not in {None, os.environ["DPM_GIT_USERNAME"]}):
        raise SystemExit(1)
except (KeyError, ValueError):
    raise SystemExit(1) from None
if match[1] == "Username":
    print(os.environ["DPM_GIT_USERNAME"])
else:
    print(os.environ["DPM_GIT_TOKEN"])
