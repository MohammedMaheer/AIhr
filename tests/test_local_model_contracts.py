"""Offline contracts for the VPS inference adapters. Never load weights or call a provider."""

import sys
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

import vps_local
from vps_local import genai_shim as ai, vertexai_shim as vertex


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    for key in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "auto")
    for name in ("gemini", "openai"):
        monkeypatch.setattr(ai, f"_{name}_client", None)
        monkeypatch.setattr(ai, f"_{name}_disabled", False)
    monkeypatch.setattr(vertex, "_embed_model_singleton", None)
    monkeypatch.setenv("SENTENCE_TRANSFORMERS_HOME", str(tmp_path))
    monkeypatch.setenv("SMARTHR_EMBED_MODEL", "offline-model")
    monkeypatch.setattr(vps_local, "REAL_GENAI", Mock(), raising=False)
    monkeypatch.setattr(vps_local, "REAL_GENAI_TYPES", ai.types, raising=False)
    for name in ("openai", "sentence_transformers"):
        monkeypatch.setitem(sys.modules, name, Mock())


def completion():
    return NS(choices=[NS(message=NS(content='{"ok":true}'), finish_reason="stop")],
              usage=NS(prompt_tokens=16, completion_tokens=4, total_tokens=20))


def check_usage(response):
    assert response.text == response.candidates[0].content.parts[0].text == '{"ok":true}'
    assert response.candidates[0].finish_reason == "STOP"
    assert vars(response.usage_metadata) == dict(
        prompt_token_count=16, candidates_token_count=4, total_token_count=20)


def test_explicit_provider_does_not_retry_elsewhere_on_failure(monkeypatch):
    import services.deepseek_provider as provider

    monkeypatch.setenv("LLM_PROVIDER", " DeepSeek ")
    monkeypatch.setattr(ai, "_get_gemini", lambda: pytest.fail("unexpected secondary provider"))
    monkeypatch.setattr(ai, "_get_openai", lambda: pytest.fail("unexpected secondary provider"))
    call = Mock(side_effect=[completion(), TimeoutError("offline")])
    monkeypatch.setattr(provider, "generate_completion", call)
    model = vertex.generative_models.GenerativeModel("fixture", system_instruction="Evidence only")
    config = vertex.generative_models.GenerationConfig(
        max_output_tokens=120, response_mime_type="application/json")
    check_usage(model.generate_content("role", generation_config=config))
    prompt, bridged = call.call_args.args
    assert prompt == "role" and bridged.system_instruction == "Evidence only"
    assert bridged.max_output_tokens == 120 and bridged.response_mime_type == "application/json"
    with pytest.raises(TimeoutError):
        model.generate_content("role")
    assert call.call_count == 2


def test_auto_primary_preserves_usage_parts_and_reuses_client(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fixture")
    monkeypatch.setenv("GEMINI_MODEL", "offline")
    factory = vps_local.REAL_GENAI.Client
    generate = factory.return_value.models.generate_content
    generate.return_value = NS(
        text='{"ok":true}', candidates=[NS(content=NS(parts=[NS(text='{"ok":true}')]))],
        usage_metadata=NS(prompt_token_count=16, candidates_token_count=4, total_token_count=20))
    config = ai.types.GenerateContentConfig(temperature=0, thinking_config=ai.types.ThinkingConfig())
    for _ in range(2):
        check_usage(ai.Client().models.generate_content("models/gemini-2.5-flash", "role", config))
    factory.assert_called_once()
    assert generate.call_args.kwargs["model"] == "offline"
    assert generate.call_args.kwargs["config"].temperature == 0
    sys.modules["openai"].OpenAI.assert_not_called()


def test_auto_fallback_preserves_json_instructions_and_limits(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "fixture")
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    monkeypatch.setenv("OPENAI_MODEL", "offline")
    vps_local.REAL_GENAI.Client.return_value.models.generate_content.side_effect = TimeoutError()
    factory = sys.modules["openai"].OpenAI
    create = factory.return_value.chat.completions.create
    create.side_effect = [completion(), TimeoutError()]
    part = ai.types.Part.from_text
    config = ai.types.GenerateContentConfig(
        system_instruction=ai.types.Content(parts=[part("Evidence only")]),
        temperature=0, seed=0, max_output_tokens=20000, stop_sequences=list("abcde"),
        response_mime_type="application/json")
    models = ai.get_default_generative_client().models
    check_usage(models.generate_content(
        "fixture", ["role", ai.types.Content(parts=[part("SQL")]), part("Python")], config))
    request = create.call_args.kwargs
    assert request["model"] == "offline" and request["temperature"] == request["seed"] == 0
    assert request["max_tokens"] == 16384 and request["stop"] == list("abcd")
    assert request["response_format"] == {"type": "json_object"}
    assert request["messages"][0] == {"role": "system", "content": "Evidence only"}
    assert request["messages"][1]["content"].startswith("role\nSQL\nPython")
    assert "JSON" in request["messages"][1]["content"]
    failed = models.generate_content("fixture", "role", config)
    assert failed.text == "{}" and failed.usage_metadata.total_token_count == 0
    factory.assert_called_once()
    assert create.call_count == 2


def test_unconfigured_clients_never_invent_a_score():
    models = ai.Client().models
    cfg = ai.types.GenerateContentConfig(response_mime_type="application/json")
    for _ in range(2):
        response = models.generate_content("fixture", "role", cfg)
        assert response.text == "{}" and response.usage_metadata.total_token_count == 0
    vps_local.REAL_GENAI.Client.assert_not_called()
    sys.modules["openai"].OpenAI.assert_not_called()


def test_embeddings_preserve_batch_order_normalization_and_local_cache(tmp_path):
    loader = sys.modules["sentence_transformers"].SentenceTransformer
    encode = loader.return_value.encode
    first = NS(tolist=lambda: [1.0, 0.0])
    second = NS(tolist=lambda: [0.0, 1.0])
    encode.side_effect = [[first, second], [second]]
    model = vertex.language_models.TextEmbeddingModel.from_pretrained("fixture")
    assert [v.values for v in model.get_embeddings(["a", "b"])] == [[1, 0], [0, 1]]
    assert model.get_embeddings("b")[0].values == [0, 1]
    loader.assert_called_once_with("offline-model", cache_folder=str(tmp_path))
    assert [call.args[0] for call in encode.call_args_list] == [["a", "b"], ["b"]]
    for call in encode.call_args_list:
        assert call.kwargs["normalize_embeddings"] and call.kwargs["batch_size"] == 32
    vps_local.REAL_GENAI.Client.assert_not_called()
    sys.modules["openai"].OpenAI.assert_not_called()


def test_missing_local_weights_propagate_without_paid_fallback():
    loader = sys.modules["sentence_transformers"].SentenceTransformer
    loader.side_effect = OSError("no local weights")
    with pytest.raises(OSError, match="no local weights"):
        vertex.language_models.TextEmbeddingModel().get_embeddings(["a"])
    assert vertex._embed_model_singleton is None
    vps_local.REAL_GENAI.Client.assert_not_called()
    sys.modules["openai"].OpenAI.assert_not_called()
