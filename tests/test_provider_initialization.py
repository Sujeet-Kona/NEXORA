from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock
from time import sleep


def test_embedding_model_initializes_once_under_concurrent_first_calls(
    monkeypatch,
):
    import backend.services.providers as providers

    initialized = []
    initialized_lock = Lock()
    start = Barrier(8)

    class StubEmbeddingService:
        def __init__(self):
            sleep(0.02)
            with initialized_lock:
                initialized.append(self)

    monkeypatch.setattr(providers, "EmbeddingService", StubEmbeddingService)
    providers.get_embedding_service.cache_clear()

    def get_instance():
        start.wait()
        return providers.get_embedding_service()

    try:
        with ThreadPoolExecutor(max_workers=8) as executor:
            instances = list(executor.map(lambda _: get_instance(), range(8)))

        assert len(initialized) == 1
        assert all(instance is instances[0] for instance in instances)
    finally:
        providers.get_embedding_service.cache_clear()
