"""decision engine: strategy records, decisions with their history, message log, engine fields on signals

  * setup_records: how each strategy's setups did in history after costs, and the engine's own test;
  * asset_decisions: the current decision per pair, held coin or futures position; decision_events: every
    change, append-only;
  * notification_log: messages with a unique fingerprint, so none goes out twice;
  * signals: source, engine_version, entry_until, forecast, risks, and two new states (PENDING_ENTRY,
    INVALIDATED), for which the state columns become wider;
  * alert_settings: notify_decisions.

Additive for existing rows. Downgrade drops the four tables, deletes nothing from signals, and writes the two
new states as EXPIRED (in signals and signal_events), because the older version does not know them.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_STATES = "('WAIT','CANDIDATE','ACTIVE','TRIGGERED','TP1','TP2','TP3','COMPLETED','STOPPED','EXPIRED')"
NEW_STATES = (
    "('WAIT','CANDIDATE','PENDING_ENTRY','ACTIVE','TRIGGERED','TP1','TP2','TP3','COMPLETED','STOPPED',"
    "'EXPIRED','INVALIDATED')"
)
OLD_TERMINAL = "('COMPLETED','STOPPED','EXPIRED')"
NEW_TERMINAL = "('COMPLETED','STOPPED','EXPIRED','INVALIDATED')"
DECISIONS = (
    "('BUY','WAIT','HOLD','PARTIAL_SELL','FULL_SELL','LONG','SHORT','HOLD_LONG','HOLD_SHORT','CLOSE_LONG',"
    "'CLOSE_SHORT')"
)
KINDS = "('pair','holding','position')"


def _json(name: str, default: str) -> sa.Column:
    return sa.Column(
        name,
        postgresql.JSONB(astext_type=sa.Text()),
        server_default=sa.text(f"'{default}'::jsonb"),
        nullable=False,
    )


def _time(name: str, *, nullable: bool = False, now: bool = False) -> sa.Column:
    default = sa.text("now()") if now else None
    return sa.Column(name, sa.DateTime(timezone=True), server_default=default, nullable=nullable)


def _states(allowed: str, terminal: str, width: int) -> None:
    op.drop_index("uq_signals_open_setup", table_name="signals")
    op.drop_constraint(op.f("ck_signals_state"), "signals", type_="check")
    op.drop_constraint(op.f("ck_signal_events_to_state"), "signal_events", type_="check")
    op.alter_column("signals", "state", type_=sa.String(width), existing_nullable=False)
    op.alter_column("signal_events", "from_state", type_=sa.String(width), existing_nullable=True)
    op.alter_column("signal_events", "to_state", type_=sa.String(width), existing_nullable=False)
    op.create_check_constraint(op.f("ck_signals_state"), "signals", f"state IN {allowed}")
    op.create_check_constraint(op.f("ck_signal_events_to_state"), "signal_events", f"to_state IN {allowed}")
    op.create_index(
        "uq_signals_open_setup",
        "signals",
        ["asset_id", "strategy_id", "setup_key"],
        unique=True,
        postgresql_where=sa.text(f"state NOT IN {terminal}"),
    )


def upgrade() -> None:
    _states(NEW_STATES, NEW_TERMINAL, 16)
    op.add_column(
        "signals",
        sa.Column("source", sa.String(length=10), server_default=sa.text("'strategy'"), nullable=False),
    )
    op.add_column("signals", sa.Column("engine_version", sa.String(length=20), nullable=True))
    op.add_column("signals", _time("entry_until", nullable=True))
    op.add_column("signals", sa.Column("forecast", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column("signals", _json("risks", "[]"))
    op.create_check_constraint(op.f("ck_signals_source"), "signals", "source IN ('strategy','engine')")
    op.add_column(
        "alert_settings",
        sa.Column("notify_decisions", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )

    op.create_table(
        "setup_records",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("strategy_key", sa.String(length=40), nullable=False),
        sa.Column("market", sa.String(length=8), nullable=False),
        sa.Column("side", sa.String(length=5), nullable=False),
        sa.Column("engine_version", sa.String(length=20), nullable=False),
        sa.Column("tier", sa.String(length=10), nullable=False),
        sa.Column("trades", sa.Integer(), nullable=False),
        sa.Column("weeks", sa.Integer(), nullable=False),
        sa.Column("mean_r", sa.Float(), nullable=True),
        sa.Column("low_r", sa.Float(), nullable=True),
        sa.Column("win_rate", sa.Float(), nullable=True),
        sa.Column("profit_factor", sa.Float(), nullable=True),
        _time("data_from"),
        _time("data_to"),
        _json("details", "{}"),
        _time("created_at", now=True),
        sa.CheckConstraint("market IN ('spot','futures')", name=op.f("ck_setup_records_market")),
        sa.CheckConstraint("side IN ('long','short','both')", name=op.f("ck_setup_records_side")),
        sa.CheckConstraint(
            "tier IN ('proven','trial','losing','unmeasured','report')", name=op.f("ck_setup_records_tier")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_setup_records")),
    )
    op.create_index(
        "ix_setup_records_newest", "setup_records", ["market", "strategy_key", sa.text("id DESC")]
    )

    op.create_table(
        "asset_decisions",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("market", sa.String(length=8), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("ref_id", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("decision", sa.String(length=12), nullable=False),
        _time("since"),
        sa.Column("price", sa.Numeric(), nullable=True),
        sa.Column("score", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("signal_id", sa.BigInteger(), nullable=True),
        _json("reasons", "[]"),
        _json("risks", "[]"),
        _json("details", "{}"),
        sa.Column("engine_version", sa.String(length=20), nullable=False),
        _time("data_as_of"),
        sa.CheckConstraint("market IN ('spot','futures')", name=op.f("ck_asset_decisions_market")),
        sa.CheckConstraint(f"kind IN {KINDS}", name=op.f("ck_asset_decisions_kind")),
        sa.CheckConstraint(f"decision IN {DECISIONS}", name=op.f("ck_asset_decisions_decision")),
        sa.ForeignKeyConstraint(
            ["signal_id"],
            ["signals.id"],
            name=op.f("fk_asset_decisions_signal_id_signals"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_asset_decisions")),
        sa.UniqueConstraint("market", "symbol", "kind", "ref_id", name="uq_asset_decisions_subject"),
    )

    op.create_table(
        "decision_events",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("market", sa.String(length=8), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("ref_id", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("from_decision", sa.String(length=12), nullable=True),
        sa.Column("to_decision", sa.String(length=12), nullable=True),
        _time("occurred_at"),
        sa.Column("price", sa.Numeric(), nullable=True),
        sa.Column("signal_id", sa.BigInteger(), nullable=True),
        _json("reasons", "[]"),
        _json("details", "{}"),
        sa.Column("engine_version", sa.String(length=20), nullable=False),
        _time("recorded_at", now=True),
        sa.CheckConstraint("market IN ('spot','futures')", name=op.f("ck_decision_events_market")),
        sa.CheckConstraint(f"kind IN {KINDS}", name=op.f("ck_decision_events_kind")),
        sa.CheckConstraint(
            f"to_decision IS NULL OR to_decision IN {DECISIONS}", name=op.f("ck_decision_events_to_decision")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_decision_events")),
    )
    op.create_index("ix_decision_events_symbol", "decision_events", ["market", "symbol", sa.text("id DESC")])
    op.execute(
        """
        CREATE FUNCTION decision_events_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION 'decision_events is append-only: % is not allowed', TG_OP;
        END $$;
        """
    )
    op.execute(
        "CREATE TRIGGER trg_decision_events_append_only BEFORE UPDATE OR DELETE ON decision_events "
        "FOR EACH ROW EXECUTE FUNCTION decision_events_append_only();"
    )
    op.execute(
        "CREATE TRIGGER trg_decision_events_no_truncate BEFORE TRUNCATE ON decision_events "
        "FOR EACH STATEMENT EXECUTE FUNCTION decision_events_append_only();"
    )

    op.create_table(
        "notification_log",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("fingerprint", sa.String(length=160), nullable=False),
        sa.Column("kind", sa.String(length=10), nullable=False),
        sa.Column("market", sa.String(length=8), nullable=True),
        sa.Column("symbol", sa.String(length=32), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=8), server_default="queued", nullable=False),
        sa.Column("attempts", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        _time("created_at", now=True),
        _time("sent_at", nullable=True),
        sa.CheckConstraint(
            "kind IN ('signal','exit','decision','health')", name=op.f("ck_notification_log_kind")
        ),
        sa.CheckConstraint(
            "status IN ('queued','sent','failed','muted')", name=op.f("ck_notification_log_status")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_notification_log")),
        sa.UniqueConstraint("fingerprint", name=op.f("uq_notification_log_fingerprint")),
    )
    op.create_index(
        "ix_notification_log_queued",
        "notification_log",
        ["id"],
        postgresql_where=sa.text("status = 'queued'"),
    )


def downgrade() -> None:
    op.drop_table("notification_log")
    op.drop_table("decision_events")
    op.execute("DROP FUNCTION decision_events_append_only()")
    op.drop_table("asset_decisions")
    op.drop_table("setup_records")
    op.drop_column("alert_settings", "notify_decisions")
    op.execute("UPDATE signals SET state = 'EXPIRED' WHERE state IN ('PENDING_ENTRY','INVALIDATED')")
    op.execute("ALTER TABLE signal_events DISABLE TRIGGER USER")
    op.execute(
        "UPDATE signal_events SET to_state = 'EXPIRED' WHERE to_state IN ('PENDING_ENTRY','INVALIDATED')"
    )
    op.execute(
        "UPDATE signal_events SET from_state = 'ACTIVE' WHERE from_state IN ('PENDING_ENTRY','INVALIDATED')"
    )
    op.execute("ALTER TABLE signal_events ENABLE TRIGGER USER")
    op.drop_constraint(op.f("ck_signals_source"), "signals", type_="check")
    for name in ("risks", "forecast", "entry_until", "engine_version", "source"):
        op.drop_column("signals", name)
    _states(OLD_STATES, OLD_TERMINAL, 10)
