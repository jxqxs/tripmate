"""R13 structured incremental thread summaries."""
import subprocess
from pathlib import Path

revision = "0016_session_memory"
down_revision = "0015_route"
branch_labels = None
depends_on = None


def _psql(sql: str) -> None:
    subprocess.run(
        ["docker", "exec", "-i", "tripmate_postgres", "psql", "-U", "postgres", "-d", "tripmate", "-v", "ON_ERROR_STOP=1"],
        input=sql,
        text=True,
        check=True,
        capture_output=True,
    )


def upgrade() -> None:
    _psql(Path(__file__).with_suffix(".sql").read_text(encoding="utf-8"))


def downgrade() -> None:
    _psql(
        "DROP INDEX IF EXISTS app.summaries_thread_seq_idx;"
        "ALTER TABLE app.summaries DROP COLUMN IF EXISTS payload;"
        "ALTER TABLE app.summaries DROP COLUMN IF EXISTS kind;"
    )
