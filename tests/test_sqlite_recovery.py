"""Exercise file-backed recovery without relying on garbage collection."""

import sqlite3
import subprocess
import sys
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from promptperp.approvals.store import ApprovalLedger
from promptperp.domain import PositionSide
from promptperp.execution.virtual_positions import (
    VirtualPositionError,
    VirtualPositionStore,
)
from promptperp.execution.virtual_routes import VirtualFillRouteRegistry
from promptperp.notifications.email_inbox import SQLiteInboxRegistry
from promptperp.reporting.equity_history import EquityHistory
from promptperp.runtime.store import SQLitePlatformStore
from promptperp.storage.accounting_sqlite import SQLiteAccountingStore

NOW = datetime(2025, 1, 1, tzinfo=timezone.utc)
LOT = dict(
    strategy_id="example",
    run_id="session",
    symbol="BTCUSDT",
    position_side=PositionSide.LONG,
)
ALLOCATION = dict(
    **LOT, event_id="share", amount=Decimal("-0.00000007"), occurred_at=NOW
)
FUNDING = dict(
    event_id="split",
    symbol="BTCUSDT",
    position_side=PositionSide.LONG,
    total_funding=Decimal("0.00000013"),
    mark_price=Decimal("50"),
    occurred_at=NOW,
)


def opened(tmp_path):
    store = VirtualPositionStore(tmp_path / "lots #1.db")
    store.initialize()
    store.open_fill(
        **LOT,
        event_id="open",
        quantity=Decimal("1"),
        price=Decimal("50"),
        commission=Decimal("0"),
        occurred_at=NOW,
    )
    return store


def test_committed_funding_replays_without_writer_and_new_event_cannot_skip_writer(
    tmp_path, monkeypatch
):
    store = opened(tmp_path)
    store.apply_funding_allocation(**ALLOCATION)
    saved = store.allocate_funding(**FUNDING)
    connect = sqlite3.connect

    class NoWait(sqlite3.Connection):
        def execute(self, sql, *args):
            if sql.startswith("PRAGMA busy_timeout"):
                sql = "PRAGMA busy_timeout=0"
            return super().execute(sql, *args)

    with closing(connect(store.path)) as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        monkeypatch.setattr(
            sqlite3, "connect", lambda *a, **kw: connect(*a, **kw, factory=NoWait)
        )
        restarted = VirtualPositionStore(store.path)
        restarted.apply_funding_allocation(**ALLOCATION)
        assert restarted.allocate_funding(**FUNDING) == saved
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            restarted.apply_funding_allocation(**{**ALLOCATION, "event_id": "unseen"})
    assert restarted.settlement("example", "session").funding == Decimal("0.00000006")


def test_race_after_read_miss_rechecks_event_before_applying(tmp_path, monkeypatch):
    store = opened(tmp_path)
    transaction = store._transaction

    @contextmanager
    def interleaved():
        VirtualPositionStore(store.path).apply_funding_allocation(**ALLOCATION)
        with transaction() as db:
            yield db

    monkeypatch.setattr(store, "_transaction", interleaved)
    store.apply_funding_allocation(**ALLOCATION)
    assert store.settlement("example", "session").funding == ALLOCATION["amount"]


@pytest.mark.parametrize(
    "edit",
    [
        "UPDATE virtual_position_events SET payload_json='{}'",
        "UPDATE virtual_position_events SET payload_hash='bad'",
        "UPDATE virtual_position_events SET event_type='OPEN_FILL'",
        "DELETE FROM virtual_positions",
    ],
)
def test_conflicting_or_missing_history_is_blocking(tmp_path, edit):
    store = opened(tmp_path)
    store.apply_funding_allocation(**ALLOCATION)
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute(edit)
    with pytest.raises(VirtualPositionError):
        store.apply_funding_allocation(**ALLOCATION)


def test_replay_checks_time_amount_and_saved_split(tmp_path):
    store = opened(tmp_path)
    store.apply_funding_allocation(**ALLOCATION)
    for changes in (
        {"occurred_at": NOW + timedelta(seconds=1)},
        {"amount": Decimal(3)},
    ):
        with pytest.raises(VirtualPositionError, match="conflicts"):
            store.apply_funding_allocation(**{**ALLOCATION, **changes})
    store.allocate_funding(**FUNDING)
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute("UPDATE virtual_funding_allocations SET amount='0'")
    with pytest.raises(VirtualPositionError, match="total"):
        store.allocate_funding(**FUNDING)


def test_connection_lifetimes_on_success_and_failure(tmp_path, monkeypatch):
    connect = sqlite3.connect
    retained = []

    def capture(*args, **kwargs):
        db = connect(*args, **kwargs)
        retained.append(db)
        return db

    monkeypatch.setattr(sqlite3, "connect", capture)
    store = opened(tmp_path)
    store.apply_funding_allocation(**ALLOCATION)
    store.apply_funding_allocation(**ALLOCATION)
    store.positions()
    store.settlement("example", "session")
    registry = VirtualFillRouteRegistry(tmp_path / "routes.db")
    registry.initialize()
    assert registry.symbols() == ()
    history = EquityHistory(
        tmp_path / "history.db", "example", initial_equity=Decimal(1)
    )
    assert history.samples(NOW, NOW) == []
    inbox = SQLiteInboxRegistry(tmp_path / "inbox.db")
    inbox.initialize()
    assert inbox.pending_replies() == ()
    assert (
        ApprovalLedger(
            tmp_path / "approval.db", operator_token_digest="0" * 64
        ).events()
        == ()
    )
    ledger = SQLiteAccountingStore(tmp_path / "ledger #1.db")
    ledger.initialize()
    ledger.integrity_check()
    ledger.operational_fingerprint()
    with pytest.raises(sqlite3.OperationalError):
        ledger.backup(tmp_path)
    assert retained
    for db in retained:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            db.execute("SELECT 1")


@pytest.mark.parametrize(
    "cls",
    [
        SQLiteAccountingStore,
        SQLitePlatformStore,
        VirtualPositionStore,
        VirtualFillRouteRegistry,
    ],
)
def test_failed_connection_setup_closes_handle(tmp_path, monkeypatch, cls):
    connect = sqlite3.connect
    opened = []

    def deny_pragma(*args, **kwargs):
        db = connect(*args, **kwargs)
        opened.append(db)
        db.set_authorizer(
            lambda op, *_: sqlite3.SQLITE_DENY
            if op == sqlite3.SQLITE_PRAGMA
            else sqlite3.SQLITE_OK
        )
        return db

    monkeypatch.setattr(sqlite3, "connect", deny_pragma)
    with pytest.raises(sqlite3.DatabaseError):
        cls(tmp_path / "state.db").initialize()
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        opened[0].execute("SELECT 1")


@pytest.mark.parametrize("first", ["storage", "accounting"])
def test_public_storage_import_does_not_depend_on_import_order(tmp_path, first):
    # Pytest collection preloads both packages and can mask circular imports.
    src = Path(__file__).resolve().parents[1] / "src"
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            """
import importlib, sys
from importlib.resources import files
sys.path.insert(0, sys.argv[1])
importlib.import_module("promptperp." + sys.argv[2])
from promptperp.storage import SCHEMA_VERSION, SQLiteAccountingStore, SQLiteShadowEventStore
from promptperp.accounting import InvestorAccountingService, ShadowAccountingSync
migrations = files("promptperp.storage.migrations")
assert len([p for p in migrations.iterdir() if p.name.endswith(".sql")]) == SCHEMA_VERSION
""",
            str(src),
            first,
        ],
        check=True,
        cwd=tmp_path,
        env={},
    )
