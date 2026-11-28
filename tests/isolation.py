"""Imported first by every test module: point every service at a throwaway folder, so the
tests never read or change the settings and data of the machine that runs them."""
import os
import tempfile

_ROOT = tempfile.mkdtemp(prefix="atrium-tests-")
for name, sub in (("ATRIUM_HOME", ""), ("ATRIUM_PEOPLE", "people.json"), ("ATRIUM_INTAKE_HOME", "intake"),
                  ("ATRIUM_WATCHDOG_HOME", "watchdog"), ("ATRIUM_AGENDA_HOME", "agenda")):
    os.environ[name] = os.path.join(_ROOT, sub) if sub else _ROOT
for sub in ("intake", "watchdog", "agenda"):
    os.makedirs(os.path.join(_ROOT, sub), exist_ok=True)
