"""Historical DDL must not acquire fields or tables from current ORM models."""
import ast
import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

VERSIONS = Path(__file__).resolve().parents[1] / "migrations/versions"


def load_revision(name):
    spec = importlib.util.spec_from_file_location("frozen_" + name, VERSIONS / name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_historical_revisions_never_import_runtime_models():
    for path in VERSIONS.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf8"))):
            imports = [node.module or ""] if isinstance(node, ast.ImportFrom) else [n.name for n in node.names] if isinstance(node, ast.Import) else []
            assert not any(name == "app" or name.startswith("app.") for name in imports), path.name


def test_0016_freezes_checkout_constraints_without_future_columns_or_tables(tmp_path):
    engine = sa.create_engine("sqlite:///" + str(tmp_path / "checkout.db"))
    references = sa.MetaData()
    for name in ("crm_orders", "crm_invoices"):
        sa.Table(name, references, sa.Column("id", sa.String(36), primary_key=True))
    references.create_all(engine)
    revision = load_revision("0016_payment_checkouts.py")
    with engine.begin() as connection:
        with Operations.context(MigrationContext.configure(connection)):
            revision.upgrade()
        inspector = sa.inspect(connection)
        assert set(inspector.get_table_names()) == {"crm_orders", "crm_invoices", "crm_payment_checkouts"}
        columns = {c["name"]: c for c in inspector.get_columns("crm_payment_checkouts")}
        assert set(columns) == {"id", "order_id", "invoice_id", "request_key", "provider", "shop_id", "request_payload", "external_id", "confirmation_url", "state", "created_at"}
        assert {name for name, column in columns.items() if column["nullable"]} == {"external_id"}
        assert {tuple(u["column_names"]) for u in inspector.get_unique_constraints("crm_payment_checkouts")} == {("invoice_id",), ("order_id", "request_key"), ("provider", "external_id")}
        assert {(tuple(f["constrained_columns"]), f["referred_table"]) for f in inspector.get_foreign_keys("crm_payment_checkouts")} == {(("order_id",), "crm_orders"), (("invoice_id",), "crm_invoices")}
        assert any(i["name"] == "ix_crm_payment_checkouts_order_id" and i["column_names"] == ["order_id"] for i in inspector.get_indexes("crm_payment_checkouts"))
        with Operations.context(MigrationContext.configure(connection)):
            revision.downgrade()
        assert set(sa.inspect(connection).get_table_names()) == {"crm_orders", "crm_invoices"}
    engine.dispose()
