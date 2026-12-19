"""Shared test setup."""
import os
import tempfile

import pytest

# Tests run in English (the source text), never ask GitHub for updates and never
# touch the user's settings file.
os.environ["BDPACK_LANG"] = "en"
os.environ["BDPACK_NO_UPDATE_CHECK"] = "1"
os.environ["BDPACK_SETTINGS"] = os.path.join(tempfile.mkdtemp(prefix="bdpack_settings_"),
                                             "settings.json")


@pytest.fixture(autouse=True)
def _clear_abort_flag():
    """Closing a MainWindow calls tools.abort(), which sets the process-wide ABORT flag
    (in the program that is the exit). Tests that close a window must not make later
    tests in the same session fail with "job cancelled"."""
    from bdpack import tools
    tools.ABORT.clear()
    yield
    tools.ABORT.clear()
