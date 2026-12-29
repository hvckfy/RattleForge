"""Pack a native worker binary after checking the platform and running its CLI."""

import hashlib
from pathlib import Path
import platform
import re
import subprocess
import sys
import zipfile


def package(target, revision):
    arch = {"x86_64": "amd64", "amd64": "amd64", "arm64": "arm64"}[platform.machine().lower()]
    system = {"darwin": "macos", "win32": "windows", "linux": "linux"}[sys.platform]
    if target != f"{system}-{arch}" or not re.fullmatch("[0-9a-f]{40}", revision):
        raise SystemExit("Incorrect platform or revision")
    binary = Path("dist/rattleforge-runner" + (".exe" if sys.platform == "win32" else ""))
    subprocess.run([binary.resolve(), "run", "--help"], check=True, timeout=60)
    with zipfile.ZipFile("rattleforge-runner-" + target + ".zip", "x") as archive:
        archive.write(binary, binary.name)
        archive.write("runner/NATIVE.md", "NATIVE.md")
        archive.write("runner/README.md", "README.md")
        archive.writestr("REVISION", revision + "\n")
        digest = hashlib.sha256(binary.read_bytes()).hexdigest()
        archive.writestr("SHA256SUMS", digest + "  " + binary.name + "\n")


if __name__ == "__main__":
    package(*sys.argv[1:])
