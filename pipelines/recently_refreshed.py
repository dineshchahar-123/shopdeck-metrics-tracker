#!/usr/bin/env python3
"""Was this output already refreshed recently -- by ANY workflow? Prints fresh=true|false.

    python pipelines/recently_refreshed.py HOURS file.json [file.json ...] >> "$GITHUB_OUTPUT"

Why (owner, 2026-12-14): golive_refresh + gm_compliance_refresh run in BOTH the nightly and the
10:00 IST gm_daily safety net (~12.6 GiB of BigQuery quota each time). gm_daily exists so the GM
report stays fresh if the nightly fails -- not to refresh it twice. GitHub delays the nightly by
1-3 h, so either one can finish first; whichever runs second calls this and skips when the other
already did the work.

It reads the copies on origin/main (fetched now), not the checkout -- the other workflow may have
pushed after this job checked out. "Fresh" means every file's generatedAt is under HOURS old;
then the fresh copies are checked out into the working tree, so later steps in this job (the
nightly's GC View reads golive_data.json) see them. Any doubt -- no file, no timestamp, git
error -- prints fresh=false, i.e. run as before.
"""
import datetime
import json
import subprocess
import sys


def main():
    hours, files = float(sys.argv[1]), sys.argv[2:]
    try:
        subprocess.run(["git", "fetch", "-q", "origin", "main"], check=True)
        now = datetime.datetime.utcnow()
        for f in files:
            body = subprocess.run(["git", "show", f"origin/main:{f}"], check=True,
                                  capture_output=True, text=True).stdout
            gen = datetime.datetime.strptime(json.loads(body)["generatedAt"], "%Y-%m-%dT%H:%M:%SZ")
            age = (now - gen).total_seconds() / 3600
            print(f"{f}: generated {age:.1f} h ago", file=sys.stderr)
            if age >= hours:
                print("fresh=false")
                return
        subprocess.run(["git", "checkout", "origin/main", "--", *files], check=True)
        print("fresh=true")
    except Exception as e:                                       # noqa: BLE001
        print(f"freshness check failed ({e}); refreshing", file=sys.stderr)
        print("fresh=false")


if __name__ == "__main__":
    main()
