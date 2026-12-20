from backend.db.database import engine


def test_database_engine_enables_pool_pre_ping():
    assert engine.pool._pre_ping is True
