import os
import tempfile
import pytest

_TEST_DB_DIR = tempfile.TemporaryDirectory(prefix="honeybadger_test_", ignore_cleanup_errors=True)

# Force isolated SQLite test DB before backend.app.config loads .env
os.environ["HONEYBADGER_DB_URL"] = f"sqlite+aiosqlite:///{_TEST_DB_DIR.name.replace(chr(92), '/')}/test_honeybadger.db"
os.environ["HONEYBADGER_ADMIN_USER"] = "admin"
os.environ["HONEYBADGER_ADMIN_PASSWORD"] = "admin"
os.environ["HONEYBADGER_SECRET"] = "test-secret-key-at-least-32-bytes-long"


@pytest.fixture(scope="session", autouse=True)
def _cleanup_test_db_dir():
    yield
    _TEST_DB_DIR.cleanup()
