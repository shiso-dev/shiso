"""The browser bundle of the apply step: build beside the live one, then switch (decision 0168).

The live folder is never written to. A build goes into `<live>.new`; the switch is two renames
(live to `<live>.previous`, new to live); a failure after the switch renames back.
"""

import os
import shlex
import shutil
import subprocess
from pathlib import Path

from base.audit.redaction import scrub_error_text


class BundleError(Exception):
    pass


class Bundle:
    def __init__(self, live: Path, command: str, cwd: Path, assets_list: Path):
        self.live, self.command, self.cwd, self.assets_list = live, command, cwd, assets_list
        self.new = live.with_name(live.name + ".new")
        self.previous = live.with_name(live.name + ".previous")
        self.switched = False
        self.saved_list: tuple[bytes | None] | None = None  # the entry list before this run

    def keep_assets_list(self) -> None:
        found = self.assets_list.read_bytes() if self.assets_list.is_file() else None
        self.saved_list = (found,)

    def build(self) -> None:
        shutil.rmtree(self.new, ignore_errors=True)
        argv = [part.format(out=self.new) for part in shlex.split(self.command)]
        done = subprocess.run(
            argv,
            cwd=self.cwd,
            env={**os.environ, "SHISO_ASSETS_LIST": str(self.assets_list)},
            capture_output=True,
            text=True,
        )
        if done.returncode != 0:
            shutil.rmtree(self.new, ignore_errors=True)
            tail = scrub_error_text((done.stderr or done.stdout).strip())[-500:]
            raise BundleError(f"The browser bundle did not build: {tail}")

    def switch(self) -> None:
        shutil.rmtree(self.previous, ignore_errors=True)
        if self.live.exists():
            self.live.rename(self.previous)
        self.new.rename(self.live)
        self.switched = True

    def rollback(self) -> None:
        """Put the previous bundle back, or drop an unused new one. The live folder is only
        touched if the switch happened. The entry list goes back too, so a later plain build does
        not include the files of a module that failed."""
        if self.saved_list is not None:
            (found,) = self.saved_list
            if found is None:
                self.assets_list.unlink(missing_ok=True)
            else:
                self.assets_list.write_bytes(found)
        if not self.switched:
            shutil.rmtree(self.new, ignore_errors=True)
            return
        shutil.rmtree(self.live, ignore_errors=True)
        if self.previous.exists():
            self.previous.rename(self.live)
        self.switched = False

    def present(self) -> bool:
        return (self.live / "index.html").is_file()
