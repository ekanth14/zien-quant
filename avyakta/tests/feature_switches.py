"""Tests of a feature paused in config/india.json (owner, 7 Dec 2026: "paused_since_30nov") switch it back on for the
test, with the values it had before the pause, so the feature stays tested and ready to come back."""
import copy
from unittest import mock

from india_terminal.market import CONFIG


def features_on(test, *names):
    """Patch CONFIG with the pre-pause value of each named switch (all of them when no name is given) for one test."""
    previous = (CONFIG.get("paused_since_30nov") or {}).get("previous") or {}
    patched = copy.deepcopy({k: CONFIG[k] for k in ("brackets", "cnc", "models", "risk") if k in CONFIG})
    for dotted, value in previous.items():
        if names and dotted not in names:
            continue
        node = patched
        *path, leaf = dotted.split(".")
        for part in path:
            node = node[part]
        node[leaf] = value
    p = mock.patch.dict(CONFIG, patched)
    p.start()
    test.addCleanup(p.stop)


def module_patch():
    """For a whole test module about the paused features: `setUpModule, tearDownModule = module_patch()`."""
    holder = {}

    class _T:
        def addCleanup(self, fn):
            holder["stop"] = fn

    def up():
        features_on(_T())

    def down():
        holder.pop("stop", lambda: None)()
    return up, down


def long_rules_off():
    """For test modules about other entry behaviour (directions, brackets, short rules) whose sample long trades are
    quiet stocks at reward:risk 1.0: the 8 Dec 2026 long rules (long_rules.py, tested in test_long_rules) off.
    `setUpModule, tearDownModule = long_rules_off()`."""
    p = mock.patch.dict(CONFIG, {"long_rules": {"enabled": False}})
    return p.start, p.stop


def single_pot():
    """For test modules about the single-account mechanics (one value for every position: leverage, directions,
    brackets, caps, guards): the two books (owner, 8 Dec 2026; books.py, tested in test_books) off.
    `setUpModule, tearDownModule = single_pot()`."""
    p = mock.patch.dict(CONFIG, {"books": {**(CONFIG.get("books") or {}), "enabled": False}})
    return p.start, p.stop


def together(*pairs):
    """Several module patches at once: `setUpModule, tearDownModule = together(module_patch(), single_pot())`."""
    def up():
        for start, _ in pairs:
            start()

    def down():
        for _, stop in reversed(pairs):
            stop()
    return up, down
