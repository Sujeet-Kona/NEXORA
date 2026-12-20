from types import SimpleNamespace

from backend.services.llm.openai_client import OpenAICompatibleLLMClient


class ClosableStream:
    def __init__(self, contents):
        self.contents = list(contents)
        self.closed = False

    def __iter__(self):
        for content in self.contents:
            yield SimpleNamespace(
                usage=None,
                choices=[
                    SimpleNamespace(
                        delta=SimpleNamespace(content=content),
                    )
                ],
            )

    def close(self):
        self.closed = True


def make_client(monkeypatch, stream):
    client = OpenAICompatibleLLMClient(
        api_key="test-key",
        model="test-model",
    )
    monkeypatch.setattr(
        client,
        "_create",
        lambda **kwargs: stream,
    )
    return client


def test_openai_stream_closes_provider_response_after_completion(monkeypatch):
    stream = ClosableStream(["first", "second"])
    client = make_client(monkeypatch, stream)

    result = list(
        client.stream(
            system_prompt="system",
            user_prompt="question",
        )
    )

    assert result == ["first", "second"]
    assert stream.closed is True


def test_openai_stream_closes_provider_response_when_consumer_cancels(
    monkeypatch,
):
    stream = ClosableStream(["first", "second"])
    client = make_client(monkeypatch, stream)

    generator = client.stream(
        system_prompt="system",
        user_prompt="question",
    )
    assert next(generator) == "first"

    generator.close()

    assert stream.closed is True
