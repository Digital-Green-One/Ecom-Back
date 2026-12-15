import uuid

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction

from apps.audit import contracts
from apps.audit.models import AuditLog, EntityRevision
from apps.kernel.context import reset_context, set_context

pytestmark = [pytest.mark.db, pytest.mark.django_db]

TABLES = ["audit_auditlog", "audit_entityrevision"]


@pytest.fixture(autouse=True)
def _clean_context():
    reset_context()
    yield
    reset_context()


def _raw(sql: str) -> None:
    with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(sql)


@pytest.fixture
def rows():
    """One AuditLog and one EntityRevision, written through the public contract."""
    contracts.record("order.create", "order", "o-1", after={"total": "10.00"})
    contracts.snapshot_revision("order", "o-1", 1, {"total": "10.00"})
    return AuditLog.objects.get(), EntityRevision.objects.get()


def test_record_stores_context_and_payload():
    actor = uuid.uuid4()
    set_context(request_id="r1", actor_id=actor, actor_role="admin", ip="1.2.3.4")

    contracts.record("order.update", "order", "o-1", before={"s": "new"}, after={"s": "paid"})

    row = AuditLog.objects.get()
    assert row.actor_id == actor
    assert row.actor_role == "admin"
    assert row.request_id == "r1"
    assert row.ip == "1.2.3.4"
    assert row.action == "order.update"
    assert (row.entity_type, row.entity_id) == ("order", "o-1")
    assert row.before == {"s": "new"}
    assert row.after == {"s": "paid"}
    assert row.at is not None


def test_record_without_context_or_payload():
    contracts.record("system.boot", "system", "1")

    row = AuditLog.objects.get()
    assert row.actor_id is None
    assert row.actor_role == ""
    assert row.before is None
    assert row.after is None


def test_snapshot_revision_stores_actor_and_snapshot():
    actor = uuid.uuid4()
    set_context(actor_id=actor)

    contracts.snapshot_revision("product", "p-1", 3, {"name": "Shirt"})

    rev = EntityRevision.objects.get()
    assert (rev.entity_type, rev.entity_id, rev.version) == ("product", "p-1", 3)
    assert rev.snapshot == {"name": "Shirt"}
    assert rev.actor_id == actor
    assert rev.at is not None


def test_record_rolled_back_with_its_transaction_leaves_no_row():
    with pytest.raises(RuntimeError), transaction.atomic():
        contracts.record("order.create", "order", "o-1")
        contracts.snapshot_revision("order", "o-1", 1, {})
        raise RuntimeError("boom")

    assert AuditLog.objects.count() == 0
    assert EntityRevision.objects.count() == 0


@pytest.mark.django_db(transaction=True)
def test_record_rolled_back_in_a_real_transaction_leaves_no_row():
    with pytest.raises(RuntimeError), transaction.atomic():
        contracts.record("order.create", "order", "o-1")
        raise RuntimeError("boom")

    assert AuditLog.objects.count() == 0


@pytest.mark.django_db(transaction=True)
def test_transactional_test_teardown_can_flush_audit_tables():
    """The test harness must be able to empty the append-only tables between tests."""
    contracts.record("order.create", "order", "o-1")
    assert AuditLog.objects.count() == 1


def test_duplicate_revision_version_is_rejected():
    contracts.snapshot_revision("order", "o-1", 1, {"a": 1})

    with pytest.raises(IntegrityError), transaction.atomic():
        contracts.snapshot_revision("order", "o-1", 1, {"a": 2})

    contracts.snapshot_revision("order", "o-1", 2, {"a": 2})
    contracts.snapshot_revision("order", "o-2", 1, {"a": 3})
    assert EntityRevision.objects.count() == 3


@pytest.mark.parametrize("table", TABLES)
def test_raw_update_is_rejected(rows, table):
    _raw(f"UPDATE {table} SET entity_id = 'tampered'")


@pytest.mark.parametrize("table", TABLES)
def test_raw_delete_is_rejected(rows, table):
    _raw(f"DELETE FROM {table}")


def test_orm_save_of_existing_audit_row_is_rejected(rows):
    audit, _ = rows
    audit.action = "tampered"

    with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
        audit.save()

    assert AuditLog.objects.get().action == "order.create"


def test_orm_queryset_delete_is_rejected(rows):
    with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
        AuditLog.objects.all().delete()

    assert AuditLog.objects.count() == 1


@pytest.mark.postgres
@pytest.mark.parametrize("table", TABLES)
def test_truncate_is_rejected(rows, table):
    _raw(f"TRUNCATE {table}")


@pytest.mark.postgres
def test_migration_revokes_mutation_privileges_from_app_role():
    """The guarded REVOKE in migration 0002 strips UPDATE/DELETE/TRUNCATE from role `app`."""
    from importlib import import_module

    migration = import_module("apps.audit.migrations.0002_append_only_triggers")
    revoke = migration.POSTGRES_INSTALL[-1]

    def privileges(table):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT p, has_table_privilege('app', %s, p) "
                "FROM unnest(ARRAY['UPDATE', 'DELETE', 'TRUNCATE', 'INSERT', 'SELECT']) AS p",
                [table],
            )
            return dict(cursor.fetchall())

    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = 'app'")
        assert cursor.fetchone(), "role `app` must exist for this test"
        for table in TABLES:
            cursor.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE ON {table} TO app")
            assert privileges(table)["UPDATE"] is True
        cursor.execute(revoke)

    for table in TABLES:
        granted = privileges(table)
        assert not any(granted[p] for p in ("UPDATE", "DELETE", "TRUNCATE"))
        assert granted["INSERT"] and granted["SELECT"]


def test_record_normalises_before_and_after_to_json():
    from decimal import Decimal

    contracts.record(
        "a", "order", "o-1", before={"n": Decimal("1.50")}, after={"id": uuid.UUID(int=1)}
    )
    row = AuditLog.objects.get()
    assert row.before == {"n": "1.50"}
    assert row.after == {"id": "00000000-0000-0000-0000-000000000001"}


def test_snapshot_revision_normalises_snapshot_to_json():
    from decimal import Decimal

    contracts.snapshot_revision("order", "o-1", 1, {"n": Decimal("2.00")})
    assert EntityRevision.objects.get().snapshot == {"n": "2.00"}


def test_record_unserialisable_payload_writes_nothing():
    with pytest.raises(TypeError):
        contracts.record("a", "order", "o-1", after={"bad": object()})
    with pytest.raises(TypeError):
        contracts.snapshot_revision("order", "o-1", 1, {"bad": object()})
    assert AuditLog.objects.count() == 0
    assert EntityRevision.objects.count() == 0
