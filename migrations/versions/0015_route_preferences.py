"""R9 route preference metadata and fixture route tables."""
import subprocess
from pathlib import Path

revision = "0015_route"
down_revision = "0014_memory"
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
    _psql("DROP TABLE IF EXISTS app.route_legs; DROP TABLE IF EXISTS app.route_candidates; DROP TABLE IF EXISTS app.trip_route_context;")
