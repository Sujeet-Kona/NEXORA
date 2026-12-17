import os

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import MetaData, create_engine, inspect
from sqlalchemy.engine import make_url


TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")


def require_test_database_url() -> str:
    if not TEST_DATABASE_URL:
        pytest.skip(
            "TEST_DATABASE_URL is not set; skipping migration tests"
        )

    database_name = make_url(TEST_DATABASE_URL).database or ""

    if "test" not in database_name.lower():
        pytest.fail(
            "TEST_DATABASE_URL must point to a dedicated migration test database"
        )

    return TEST_DATABASE_URL


@pytest.fixture()
def migration_config():
    config = Config("alembic.ini")

    config.set_main_option(
        "sqlalchemy.url",
        require_test_database_url(),
    )

    return config


@pytest.fixture()
def migration_engine():
    engine = create_engine(
        require_test_database_url(),
    )

    yield engine

    engine.dispose()


def reset_migration_database(migration_engine):
    metadata = MetaData()

    metadata.reflect(bind=migration_engine)

    with migration_engine.begin() as connection:
        metadata.drop_all(bind=connection)


def test_migration_upgrade_creates_users_table(
    migration_config,
    migration_engine,
):
    reset_migration_database(migration_engine)
    command.upgrade(migration_config, "head")

    inspector = inspect(migration_engine)

    assert "users" in inspector.get_table_names()
    assert "alembic_version" in inspector.get_table_names()

    columns = {
        column["name"]
        for column in inspector.get_columns("users")
    }

    assert columns == {
        "id",
        "email",
        "full_name",
        "created_at",
        "password_hash",
        "role",
    }
    assert "documents" in inspector.get_table_names()

    document_columns = {
        column["name"]
        for column in inspector.get_columns("documents")
    }

    assert document_columns == {
        "id",
        "organization_id",
        "uploaded_by",
        "name",
        "storage_key",
        "file_size",
        "content_type",
        "page_count",
        "word_count",
        "character_count",
        "status",
        "failure_reason",
        "processing_attempt_id",
        "processing_lease_expires_at",
        "active_generation_id",
        "version",
        "created_at",
        "updated_at",
    }

    document_foreign_keys = {
        (
            tuple(foreign_key["constrained_columns"]),
            foreign_key["referred_table"],
            tuple(foreign_key["referred_columns"]),
        )
        for foreign_key in inspector.get_foreign_keys("documents")
    }

    assert document_foreign_keys == {
        (
            ("organization_id",),
            "organizations",
            ("id",),
        ),
        (
            ("uploaded_by",),
            "users",
            ("id",),
        ),
    }

    primary_key = inspector.get_pk_constraint("users")
    assert primary_key["constrained_columns"] == ["id"]

    unique_constraints = inspector.get_unique_constraints("users")
    assert {
        column
        for constraint in unique_constraints
        for column in constraint["column_names"]
    } == {"email"}

    assert "document_chunks" in inspector.get_table_names()
    assert "document_generation_write_intents" in inspector.get_table_names()
    assert "document_cleanup_jobs" in inspector.get_table_names()

    write_intent_columns = {
        column["name"]
        for column in inspector.get_columns("document_generation_write_intents")
    }
    assert write_intent_columns == {
        "id",
        "generation_id",
        "document_id",
        "organization_id",
        "attempt_id",
        "status",
        "expires_at",
        "created_at",
        "completed_at",
    }

    cleanup_job_columns = {
        column["name"]
        for column in inspector.get_columns("document_cleanup_jobs")
    }
    assert cleanup_job_columns == {
        "id",
        "job_type",
        "generation_id",
        "generation_ids",
        "document_id",
        "organization_id",
        "storage_key",
        "status",
        "attempts",
        "next_attempt_at",
        "lease_token",
        "lease_expires_at",
        "last_error",
        "created_at",
        "updated_at",
    }
    # These records must survive deletion of their document/generation rows.
    assert inspector.get_foreign_keys("document_generation_write_intents") == []
    assert inspector.get_foreign_keys("document_cleanup_jobs") == []
    cleanup_indexes = {
        index["name"]
        for index in inspector.get_indexes("document_cleanup_jobs")
    }
    assert "uq_document_cleanup_generation_scope" in cleanup_indexes
    assert "uq_document_cleanup_document_tombstone" in cleanup_indexes

    chunk_columns = {
        column["name"]
        for column in inspector.get_columns("document_chunks")
    }

    assert chunk_columns == {
        "id",
        "document_id",
        "organization_id",
        "chunk_index",
        "text",
        "page_start",
        "page_end",
        "created_at",
    }


def test_migration_downgrade_removes_users_table(
    migration_config,
    migration_engine,
):
    reset_migration_database(migration_engine)
    command.upgrade(migration_config, "head")

    assert "users" in inspect(migration_engine).get_table_names()

    command.downgrade(migration_config, "base")

    tables = inspect(migration_engine).get_table_names()

    assert "users" not in tables

    command.upgrade(migration_config, "head")

    assert "users" in inspect(migration_engine).get_table_names()


def test_migration_creates_audit_logs_table(
    migration_config,
    migration_engine,
):
    reset_migration_database(migration_engine)
    command.upgrade(migration_config, "head")

    inspector = inspect(migration_engine)

    assert "audit_logs" in inspector.get_table_names()

    columns = {
        column["name"]
        for column in inspector.get_columns("audit_logs")
    }

    assert columns == {
        "id",
        "organization_id",
        "actor_user_id",
        "action",
        "resource_type",
        "resource_id",
        "request_id",
        "success",
        "details",
        "created_at",
    }

    foreign_keys = {
        (
            tuple(foreign_key["constrained_columns"]),
            foreign_key["referred_table"],
        )
        for foreign_key in inspector.get_foreign_keys("audit_logs")
    }

    assert foreign_keys == {
        (("organization_id",), "organizations"),
        (("actor_user_id",), "users"),
    }

    index_names = {
        index["name"]
        for index in inspector.get_indexes("audit_logs")
    }

    assert "ix_audit_logs_organization_created" in index_names

    command.downgrade(migration_config, "base")

    assert "audit_logs" not in inspect(
        migration_engine
    ).get_table_names()
