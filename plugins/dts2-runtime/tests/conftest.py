"""Give each pytest run one temp folder and remove it at the end.

Many tests call tempfile.mkdtemp without cleaning up, so every run used to leave hundreds of folders in the system temp dir.
Pointing TMPDIR at a folder this run owns covers the tests, their xdist workers and the scripts they start."""
from __future__ import annotations

import os
import shutil
import tempfile

import pytest


def pytest_configure(config: pytest.Config) -> None:
    if hasattr(config, "workerinput"):  # an xdist worker inherits the controller's TMPDIR
        return
    previous: str | None = os.environ.get("TMPDIR")
    folder: str = tempfile.mkdtemp(prefix="dt-tests-")
    os.environ["TMPDIR"] = folder
    tempfile.tempdir = None  # drop the cached value so this process reads TMPDIR again

    def restore() -> None:
        if previous is None:
            os.environ.pop("TMPDIR", None)
        else:
            os.environ["TMPDIR"] = previous
        tempfile.tempdir = None
        shutil.rmtree(folder, ignore_errors=True)

    config.add_cleanup(restore)
