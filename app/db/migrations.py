from __future__ import annotations

from sqlalchemy import Engine, inspect, text


def ensure_schema_compatibility(target_engine: Engine) -> None:
    """Apply idempotent additive column migrations for existing SQLite and PostgreSQL databases."""
    inspector = inspect(target_engine)
    table_names = set(inspector.get_table_names())

    if "member_rewards" in table_names:
        existing_columns = {col["name"] for col in inspector.get_columns("member_rewards")}
        with target_engine.begin() as conn:
            if "task_id" not in existing_columns:
                conn.execute(
                    text(
                        "ALTER TABLE member_rewards "
                        "ADD COLUMN task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL"
                    )
                )
                conn.execute(
                    text(
                        "CREATE INDEX IF NOT EXISTS ix_member_rewards_task_id "
                        "ON member_rewards (task_id)"
                    )
                )
            if "name_task" not in existing_columns:
                conn.execute(
                    text("ALTER TABLE member_rewards ADD COLUMN name_task VARCHAR(255)")
                )
            if "ticket_code" not in existing_columns:
                conn.execute(
                    text("ALTER TABLE member_rewards ADD COLUMN ticket_code VARCHAR(32)")
                )
                conn.execute(
                    text(
                        "CREATE INDEX IF NOT EXISTS ix_member_rewards_ticket_code "
                        "ON member_rewards (ticket_code)"
                    )
                )
