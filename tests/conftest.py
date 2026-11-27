"""Shared fixtures: a hidden Tk root and an App with a fast test PIN ("1234")."""

from __future__ import annotations

import tkinter as tk
from unittest import mock

import pytest

from mullvad_locker import config as cfgmod
from mullvad_locker import crypto, main


@pytest.fixture()
def root():
    r = tk.Tk()
    r.withdraw()
    yield r
    r.destroy()


@pytest.fixture()
def app(root, tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    rec = crypto.hash_pin("1234", time_cost=1, memory_cost=64, parallelism=1)
    cfg = cfgmod.Config(browser_path=r"C:\x\mullvadbrowser.exe", pin=rec, lock_action="cover")
    a = main.App(root, cfg, crypto.PinGuard(rec, cfg))
    a.quit = mock.Mock()  # type: ignore[method-assign]
    return a
