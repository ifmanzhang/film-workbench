"""Windows ISO mount traversal for newly owned disposable test directories."""
import csv
import os
import re
import subprocess


def allow_iso_mount_traversal(directory):
    if os.name != "nt":
        return
    # OWNER RIGHTS-only tempfile ACLs can attach an ISO without loading media.
    # Add explicit read/traverse for the same user, never Everyone or another SID.
    options = {"capture_output": True, "text": True, "check": True,
               "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    identity = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], **options)
    rows = list(csv.reader(identity.stdout.strip().splitlines()))
    if len(rows) != 1 or len(rows[0]) != 2 or not re.fullmatch(r"S-1-(?:\d+-)+\d+", rows[0][1]):
        raise ValueError("Cannot identify the current test user's SID")
    subprocess.run(["icacls", str(directory), "/grant", "*" + rows[0][1] + ":(OI)(CI)RX"], **options)
