"""Pytest configuration and GitHub Actions failure annotation emitter."""
from __future__ import annotations

import os
import pytest


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    if rep.failed and os.environ.get("GITHUB_ACTIONS") == "true":
        msg = str(rep.longreprtext)[-1500:].replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        print(f"\n::error title={rep.nodeid}::{msg}", flush=True)
