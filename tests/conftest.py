import os

# Disable the production polling worker in unit tests; dispatcher behavior is tested directly.
os.environ["ENVIRONMENT"] = "testing"
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.db.database import get_db
from backend.db.models import Base
from backend.dependencies.database import get_session_factory
from backend.main import app


TEST_DATABASE_URL = "sqlite:///:memory:"

engine = create_engine(
    TEST_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)

TestingSessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine,
)


@pytest.fixture()
def db():
    Base.metadata.create_all(bind=engine)

    session = TestingSessionLocal()

    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=engine)


@pytest.fixture()
def session_factory():
    return TestingSessionLocal


@pytest.fixture()
def postgres_db():
    """Isolated PostgreSQL schema for real database/vector-store race tests."""
    database_url = os.getenv("TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("TEST_DATABASE_URL is required for PostgreSQL integration tests")

    schema_name = f"nexora_it_{uuid4().hex}"
    admin_engine = create_engine(database_url)
    test_engine = None

    try:
        with admin_engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema_name}"'))

        test_engine = create_engine(
            database_url,
            connect_args={"options": f"-csearch_path={schema_name}"},
        )
        Base.metadata.create_all(bind=test_engine)
        postgres_session_factory = sessionmaker(
            autocommit=False,
            autoflush=False,
            bind=test_engine,
        )
        session = postgres_session_factory()
        try:
            yield session
        finally:
            session.close()
    finally:
        if test_engine is not None:
            test_engine.dispose()
        with admin_engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
        admin_engine.dispose()


@pytest.fixture(autouse=True)
def _reset_login_throttle():
    from backend.services.auth_service import login_throttle

    login_throttle.clear()

    yield

    login_throttle.clear()


@pytest.fixture()
def client():
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db = TestingSessionLocal()

        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_session_factory] = (
        lambda: TestingSessionLocal
    )

    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(bind=engine)


@pytest.fixture(autouse=True)
def reset_request_throttles():
    from backend.services.request_throttle import (
        openrouter_free_throttle,
        query_throttle,
        upload_throttle,
    )

    for throttle in (
        openrouter_free_throttle,
        query_throttle,
        upload_throttle,
    ):
        throttle.clear()
    yield
