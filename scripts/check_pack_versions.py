#!/usr/bin/env python3
"""CI check: every pack whose files changed must bump its version.

Compares each pack under shconfparser/packs/ with the same pack at BASE
(default: origin/master). A pack whose files differ but whose version did not
increase fails the check. New packs pass. Exit code 1 on any failure.

Usage:
    python scripts/check_pack_versions.py [BASE]
"""

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKS = "shconfparser/packs"


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout


def version(text: str) -> tuple:
    m = re.search(r"^version:\s*['\"]?(\d+)\.(\d+)\.(\d+)", text, re.MULTILINE)
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


def main() -> int:
    base = sys.argv[1] if len(sys.argv) > 1 else "origin/master"
    try:
        changed = git("diff", "--name-only", base, "--", PACKS).split()
    except subprocess.CalledProcessError as e:
        print(f"cannot diff against {base}: {e.stderr.strip()}")
        return 1
    folders = sorted({str(Path(f).parent) for f in changed})
    failed = 0
    for folder in folders:
        meta = Path(folder) / "pack.yaml"
        if not (ROOT / meta).exists():
            continue  # pack removed
        new = version((ROOT / meta).read_text(encoding="utf-8"))
        try:
            old = version(git("show", f"{base}:{meta.as_posix()}"))
        except subprocess.CalledProcessError:
            print(f"new   {folder} {'.'.join(map(str, new))}")
            continue
        name = Path(folder).relative_to(PACKS).as_posix()
        if new <= old:
            failed += 1
            print(
                f"FAIL  {name}: files changed but version {'.'.join(map(str, new))} "
                f"is not above {'.'.join(map(str, old))} - bump it in {meta}"
            )
        else:
            print(f"ok    {name} {'.'.join(map(str, old))} -> {'.'.join(map(str, new))}")
    if not folders:
        print("no pack changes")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
