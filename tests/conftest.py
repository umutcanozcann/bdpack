"""Shared test setup."""
import pytest


@pytest.fixture(autouse=True)
def _clear_abort_flag():
    """Closing a MainWindow calls tools.abort(), which sets the process-wide ABORT flag
    (in the program that is the exit). Tests that close a window must not make later
    tests in the same session fail with "job cancelled"."""
    from bdpack import tools
    tools.ABORT.clear()
    yield
    tools.ABORT.clear()
