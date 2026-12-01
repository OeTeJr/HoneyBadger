import os
from pathlib import Path
from pydantic import BaseModel
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
# In Docker BASE_DIR is /app/backend, parent is /app
PROJECT_ROOT = BASE_DIR.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)

RELEASES_DIR = BASE_DIR / "releases"
RELEASES_DIR.mkdir(parents=True, exist_ok=True)

# Load .env file from project root or backend dir
env_path = PROJECT_ROOT / ".env"
if not env_path.exists():
    env_path = BASE_DIR / ".env"
if env_path.exists():
    load_dotenv(dotenv_path=env_path)

def get_database_url() -> str:
    """
    Returns the configured database URL.
    Supports PostgreSQL via asyncpg or SQLite fallback.
    Automatically converts postgresql:// -> postgresql+asyncpg://.
    """
    raw_url = os.getenv("HONEYBADGER_DB_URL")

    # If individual Postgres env vars are provided:
    if not raw_url and os.getenv("POSTGRES_DB"):
        user = os.getenv("POSTGRES_USER", "postgres")
        pwd = os.getenv("POSTGRES_PASSWORD", "postgres")
        host = os.getenv("POSTGRES_HOST", "localhost")
        port = os.getenv("POSTGRES_PORT", "5432")
        db = os.getenv("POSTGRES_DB", "honeybadger")
        raw_url = f"postgresql+asyncpg://{user}:{pwd}@{host}:{port}/{db}"

    if not raw_url:
        return f"sqlite+aiosqlite:///{DATA_DIR / 'honeybadger.db'}"

    # Auto-convert standard postgresql prefixes to asyncpg
    if raw_url.startswith("postgresql://"):
        raw_url = "postgresql+asyncpg://" + raw_url[len("postgresql://"):]
    elif raw_url.startswith("postgres://"):
        raw_url = "postgresql+asyncpg://" + raw_url[len("postgres://"):]
    elif raw_url.startswith("sqlite://") and not raw_url.startswith("sqlite+aiosqlite://"):
        raw_url = "sqlite+aiosqlite://" + raw_url[len("sqlite://"):]

    return raw_url

class Settings(BaseModel):
    app_name: str = "HoneyBadger"
    version: str = "2.0.13"
    host: str = os.getenv("HONEYBADGER_HOST", "0.0.0.0")
    port: int = int(os.getenv("HONEYBADGER_PORT", "8000"))
    db_url: str = get_database_url()
    secret_key: str = os.getenv("HONEYBADGER_SECRET", "honeybadger-secret-key-change-in-production")
    releases_dir: Path = RELEASES_DIR

    # Authentication & Session
    jwt_algorithm: str = "HS256"
    jwt_expire_hours: int = int(os.getenv("HONEYBADGER_JWT_EXPIRE_HOURS", "24"))
    initial_admin_username: str = os.getenv("HONEYBADGER_ADMIN_USER", "admin")
    initial_admin_password: str = os.getenv("HONEYBADGER_ADMIN_PASSWORD", "admin")

    # Authentik OIDC
    authentik_enabled: bool = bool(os.getenv("AUTHENTIK_CLIENT_ID") or os.getenv("AUTHENTIK_BASE_URL"))
    authentik_base_url: str = os.getenv("AUTHENTIK_BASE_URL", "").rstrip("/")
    authentik_client_id: str = os.getenv("AUTHENTIK_CLIENT_ID", "")
    authentik_client_secret: str = os.getenv("AUTHENTIK_CLIENT_SECRET", "")
    authentik_redirect_uri: str = os.getenv("AUTHENTIK_REDIRECT_URI", "")
    authentik_application_slug: str = os.getenv("AUTHENTIK_APPLICATION_SLUG", "")

    # Agent Zero-Trust Enrollment
    fleet_enrollment_token: str = os.getenv("HONEYBADGER_ENROLLMENT_TOKEN", "hb_fleet_enroll_key")
    force_https: bool = os.getenv("HONEYBADGER_FORCE_HTTPS", "true").lower() in ("1", "true", "yes")

settings = Settings()
