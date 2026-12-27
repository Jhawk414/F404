"""Write ``THIRD_PARTY_LICENSES.txt`` from the crates locked in ``solver/Cargo.lock``.

    python solver/third_party_licenses.py           # regenerate
    python solver/third_party_licenses.py --check   # exit 1 if it is out of date

Needs ``cargo``. Texts are copied from the downloaded crate sources, and crates
that ship the same text share one copy.
"""

import json
from pathlib import Path
import subprocess
import sys

SOLVER = Path(__file__).resolve().parent
OUTPUT = SOLVER.parent / "THIRD_PARTY_LICENSES.txt"
LICENSE_PREFIXES = ("LICENSE", "LICENCE", "COPYING", "COPYRIGHT", "NOTICE", "UNLICENSE")
HEADER = """\
Third-party Rust crates in the f404 solver extension
Generated from solver/Cargo.lock by solver/third_party_licenses.py. Do not edit.

The compiled module f404._solver._cycle_core is built from the crates below, and
from the Rust standard library (MIT OR Apache-2.0, https://www.rust-lang.org).
Some crates are only used at build time or on some platforms.
"""


def render() -> str:
    command = ["cargo", "metadata", "--locked", "--format-version", "1",
               "--manifest-path", str(SOLVER / "Cargo.toml")]
    metadata = json.loads(subprocess.run(command, check=True, stdout=subprocess.PIPE).stdout)
    crates = sorted((p for p in metadata["packages"] if p["source"]),
                    key=lambda p: (p["name"], p["version"]))
    lines, texts = [], {}
    for crate in crates:
        name = f"{crate['name']} {crate['version']}"
        lines.append(f"{name}: {crate['license']}")
        files = sorted(f for f in Path(crate["manifest_path"]).parent.iterdir()
                       if f.is_file() and f.name.upper().startswith(LICENSE_PREFIXES))
        if not files:
            raise SystemExit(f"{name} ships no license file: add its text by hand")
        for f in files:
            text = "\n".join(line.rstrip() for line in f.read_text(encoding="utf-8").splitlines())
            texts.setdefault(text.strip("\n"), []).append(f"{name} ({f.name})")
    rule = "=" * 80
    sections = [f"{rule}\n" + "\n".join(users) + f"\n{rule}\n\n{text}\n"
                for text, users in texts.items()]
    return "\n".join([HEADER, *lines, "", *sections])


if __name__ == "__main__":
    text = render()
    if sys.argv[1:] == ["--check"]:
        if not OUTPUT.is_file() or OUTPUT.read_text(encoding="utf-8") != text:
            sys.exit(f"{OUTPUT.name} is out of date: run python solver/third_party_licenses.py")
    else:
        OUTPUT.write_bytes(text.encode("utf-8"))
