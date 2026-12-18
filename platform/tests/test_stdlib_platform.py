"""The folder name platform/ must not shadow the stdlib `platform` module."""

import platform
import sys
import sysconfig
from pathlib import Path

STDLIB = Path(sysconfig.get_path("stdlib")).resolve()


def test_stdlib_platform_under_pytest():
    assert Path(platform.__file__).resolve().parent == STDLIB
    assert platform.system() in {"Linux", "Windows", "Darwin"}


def test_stdlib_platform_under_manage_py(run_python):
    code = "import platform; print(platform.__file__); print(platform.system())"
    proc = run_python(argv=[sys.executable, "manage.py", "shell", "-c", code])
    assert proc.returncode == 0, proc.stderr
    path, system = proc.stdout.split()[-2:]  # shell may print an auto-import banner first
    assert Path(path).resolve().parent == STDLIB
    assert system == platform.system()
