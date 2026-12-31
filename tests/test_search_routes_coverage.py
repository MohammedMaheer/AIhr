"""Synthetic evidence for the legacy search pipelines. No app startup or providers."""

import asyncio
import inspect
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

import main


USER = {"id": 42, "company": {"company_id": 17}}
QUERY = "Role: Analyst"
OPTIMIZED = "Analyst SQL Python"


def hit(key, relevance=0.5, **derived):
    doc = SimpleNamespace(name=f"documents/{key}", derived_struct_data=derived)
    return SimpleNamespace(id=key, relevance_score=relevance, document=doc)


def analysis(name, score, years=5):
    overview = {"name": name, "experience_years": f"{years} years", "match_status": "Reviewed"}
    return {
        "success": True,
        "match_score": score,
        "analysis_json": {"candidate_name": name, "matching_skills": ["SQL"]},
        "hr_scorecard": {"candidate_overview": overview},
    }


@pytest.fixture
def model(monkeypatch):
    generate = Mock(side_effect=RuntimeError("offline"))
    client = SimpleNamespace(models=SimpleNamespace(generate_content=generate))
    monkeypatch.setattr(main, "gemini_client", lambda: client)
    monkeypatch.setattr(main, "using_deepseek", lambda: False)
    # The local GenAI shim lacks this SDK config type.
    if not hasattr(main.types, "SafetySetting"):
        monkeypatch.setattr(main.types, "SafetySetting", SimpleNamespace, raising=False)
    return generate


def test_single_query_retries_and_normalizes_split_json(model):
    payload = json.dumps({
        "optimized_query": '("Python" OR python) AND SQL NOT (sql) Analyst',
        "extracted_info": {"key_skills": ["Python", "SQL"]},
    })
    parts = [SimpleNamespace(text=text) for text in ("```json\n" + payload[:25], payload[25:] + "\n```")]
    candidate = SimpleNamespace(content=SimpleNamespace(parts=parts))
    model.side_effect = [TimeoutError(), SimpleNamespace(text=None, candidates=[candidate])]

    result = main.extract_keywords_for_single_query(QUERY)

    assert model.call_args_list[0].kwargs["model"] != model.call_args_list[1].kwargs["model"]
    assert result["success"] and result["original_query"] == QUERY
    assert result["enhanced_query"] == result["optimized_query"] == "Python SQL Analyst"
    assert result["extracted_info"]["key_skills"] == ["Python", "SQL"]


@pytest.mark.parametrize(("raw", "expected"), [
    ('{"optimized_query":"Analyst SQL Python", "extracted_info": [', OPTIMIZED),
    ('{"query_components":{"experience_part":"Senior","skills_part":"SQL",'
     '"role_part":"Analyst","domain_part":"Finance","extra":"unfin', "Senior SQL Analyst Finance"),
    (json.dumps({"optimized_query": " ".join(f"skill{i}" for i in range(50))}),
     " ".join(f"skill{i}" for i in range(40))),
])
def test_single_query_recovers_complete_terms_and_limits_length(model, raw, expected):
    model.side_effect = [SimpleNamespace(text=raw)]
    result = main.extract_keywords_for_single_query(QUERY)
    assert result["success"]
    assert result["optimized_query"] == expected


def test_model_outage_uses_original_terms_without_inventing_skills(model):
    query = "Senior Analyst with Python and SQL for Fintech, analyst"
    result = main.extract_keywords_for_single_query(query)
    assert model.call_count > 1
    assert result["fallback"] and not result["success"]
    assert result["optimized_query"] == "Senior Python SQL Analyst Fintech"
    assert result["extracted_info"]["must_have_requirements"] == ["Python", "SQL"]
    assert result["extracted_info"]["domain_areas"] == ["Fintech"]
    assert result["extracted_info"]["job_titles"][0] == "Analyst"


def test_ranker_maps_original_indices_and_keeps_unranked_rows(model):
    rows = [
        {"id": "a", "gemini_analysis": analysis("Alpha", 80)},
        {"id": "b", "gemini_analysis": {"success": False}},
        {"id": "c", "gemini_analysis": analysis("Gamma", 65)},
    ]
    ranking = {"ranked_candidates": [
        {"index": 99, "final_score": 100},
        {"index": 2, "final_score": 93, "ranking_reason": "SQL", "concerns": ["Limited tenure"]},
    ]}
    model.side_effect = [SimpleNamespace(text="```json\n" + json.dumps(ranking) + "\n```")]
    ranked = main.rank_results_with_llm(rows, QUERY, {})

    assert [row["id"] for row in ranked] == ["c", "a", "b"]
    first = ranked[0]["gemini_analysis"]
    assert first["llm_ranked"] and first["match_score"] == 93
    assert first["ranking_reason"] == "SQL"
    assert first["ranking_concerns"] == ["Limited tenure"]
    assert ranked[1]["gemini_analysis"]["match_score"] == 80
    assert not ranked[2]["gemini_analysis"]["success"]


def test_invalid_ranking_preserves_scores_and_order(model):
    model.side_effect = [SimpleNamespace(text="not JSON")]
    rows = [{"id": name, "gemini_analysis": analysis(name, score)}
            for name, score in [("Alpha", 60), ("Beta", 90)]]
    ranked = main.rank_results_with_llm(rows, QUERY, {})
    model.assert_called_once()
    assert [(r["id"], r["gemini_analysis"]["match_score"]) for r in ranked] == [
        ("Alpha", 60), ("Beta", 90)
    ]


def test_dedup_breaks_relevance_ties_by_position_and_floors_deep_bonus():
    first = [hit(str(i)) for i in range(14)]
    better_position = hit("1")
    rows = main.deduplicate_search_results({
        "skills": {"results": first},
        "role": {"results": [better_position]},
    }, {"skills": 2.0})
    by_id = {row["document"].id: row for row in rows}
    assert len(rows) == len(by_id) == 14
    assert by_id["13"]["total_score"] == pytest.approx(0.5 * 2)
    merged = by_id["1"]
    assert merged["document"] is better_position
    assert (merged["best_search"], merged["best_position"]) == ("role", 0)
    assert merged["total_score"] == pytest.approx((0.5 + 0.92) * 2 + 0.6 * 1.5 + 0.5)


@pytest.fixture
def backend(monkeypatch, model):
    prepared = {
        "success": True,
        "optimized_query": OPTIMIZED,
        "extracted_info": {
            "seniority_level": "Senior", "experience_years": "5 years",
            "key_skills": ["SQL", "Python"], "job_titles": ["Analyst"],
            "domain_areas": ["Finance"],
        },
    }
    fake = SimpleNamespace(
        prepare=Mock(return_value=prepared),
        search=Mock(return_value=SimpleNamespace(results=[])),
        request=Mock(side_effect=lambda query, user_context, result_count, **kwargs: query),
        check_search_limit=Mock(),
        read=Mock(return_value=(None, b"synthetic")),
        direct=Mock(return_value=analysis("Scan", 94)),
        score=AsyncMock(),
        analyze=Mock(),
    )
    monkeypatch.setenv("SMARTHR_LOCAL_MODE", "1")
    monkeypatch.setattr(main, "GCS_BUCKET_NAME", "test-bucket")
    monkeypatch.setattr(main, "get_company_resources", lambda user: ("test-bucket", "test-store"))
    monkeypatch.setattr(main, "get_db_manager", lambda: fake)
    monkeypatch.setattr(main, "_prepare_search_input", fake.prepare)
    monkeypatch.setattr(main, "get_search_client", lambda: fake)
    monkeypatch.setattr(main, "create_universal_search_request", fake.request)
    monkeypatch.setattr(main, "get_file_content_and_bytes_from_gcs", fake.read)
    monkeypatch.setattr(main, "send_file_to_gemini_directly", fake.direct)
    monkeypatch.setattr(main, "analyze_resume_with_hr_scorecard", fake.score)
    monkeypatch.setattr(main, "analyze_resume_with_gemini", fake.analyze)
    return fake


def test_search_and_analyze_prefers_file_text_then_snippets_and_isolates_failures(backend):
    file_hit = hit("file", link="gs://test-bucket/file.pdf", snippets=[{"text": "partial"}])
    file_hit.document.struct_data = {"title": "Analyst"}
    backend.search.return_value.results = [
        file_hit,
        hit("bad", snippets=[{"content": "unreadable"}]),
        hit("other", link="gs://other-bucket/file.pdf",
            snippets=[{"text": "SQL"}, {"extractive_segment": "Python"}]),
        hit("empty"),
    ]
    backend.read.return_value = ("full text", b"synthetic")
    backend.analyze.side_effect = [analysis("File", 71), ValueError("bad input"), analysis("Other", 87)]
    result = asyncio.run(main.search_and_analyze_resume(QUERY, 4, USER))

    backend.request.assert_called_once_with(query=QUERY, user_context=USER, result_count=4)
    backend.read.assert_called_once_with("file.pdf", None)
    backend.direct.assert_not_called()
    assert backend.analyze.call_args_list == [
        call("full text", QUERY), call("unreadable", QUERY), call("SQL Python", QUERY)
    ]
    assert [r["id"] for r in result["results"]] == ["file", "bad", "other", "empty"]
    assert result["results"][0]["content"] == {"title": "Analyst"}
    assert result["results"][1]["gemini_analysis"]["error"] == "bad input"
    assert not result["results"][3]["gemini_analysis"]["success"]
    assert [a["match_score"] for a in result["all_analyses"]] == [87, 71, 0, 0]
    assert result["top_result_analysis"] == analysis("Other", 87)


def test_multi_query_combines_weighted_matches_despite_one_failed_search(backend):
    def search(query):
        if query == "Finance":
            raise TimeoutError("domain unavailable")
        hits = {
            "Senior 5 years professional": [hit("shared", 0.2, snippets=[{"text": "old"}])],
            "SQL Python": [hit("shared", 0.8, snippets=[{"text": "best"}])],
            "Analyst": [hit("scan", 0.9, link="gs://test-bucket/scan.pdf")],
        }
        return SimpleNamespace(results=hits[query])

    backend.search.side_effect = search
    backend.score.return_value = analysis("Shared", 71)
    result = asyncio.run(main.multi_query_search_and_analyze(QUERY, 15, True, USER))

    backend.check_search_limit.assert_called_once_with(17)
    assert {c.args[0] for c in backend.search.call_args_list} == {
        "Senior 5 years professional", "SQL Python", "Analyst", "Finance"
    }
    assert all(c.args[1:] == (USER, 10) for c in backend.request.call_args_list)
    assert result["search_results_count"] == {"experience": 1, "skills": 1, "role": 1, "domain": 0}
    assert result["deduplication_stats"] == {
        "total_raw_results": 3, "unique_documents": 2, "duplicates_removed": 1,
        "multi_search_documents": 1, "deduplication_rate": 33.33,
    }
    shared, scan = result["results"]
    assert [shared["id"], scan["id"]] == ["shared", "scan"]
    assert shared["found_in_searches"] == ["experience", "skills"]
    assert shared["best_search"] == "skills"
    assert shared["combined_score"] == pytest.approx(1.2 + 0.6 * 1.8 * 1.2 + 0.5)
    backend.score.assert_awaited_once_with("best", "SQL Python", "Analyst", file_path="documents/shared")
    backend.direct.assert_called_once_with(b"synthetic", "scan.pdf", "SQL Python")
    assert result["top_result_analysis"] == scan["gemini_analysis"]


@pytest.mark.parametrize("pipeline", ["enhanced", "internal"])
def test_strict_search_removes_high_score_without_required_experience(backend, model, pipeline):
    query = "Analyst with at least 5 years of experience"
    backend.search.return_value.results = [
        hit("junior", snippets=[{"text": "one year"}]),
        hit("qualified", snippets=[{"content": "six years"}]),
    ]
    qualified = analysis("Qualified", 77, years=6)
    backend.score.side_effect = [analysis("Junior", 98, years=1), qualified]

    if pipeline == "enhanced":
        route = inspect.unwrap(main.enhanced_search_with_single_query)
        result = asyncio.run(route(request=None, query=query, result_count=2,
                                   use_llm_optimization=False, user=USER))
        assert result["candidate_pool_size"] > 2
        assert result["exact_match_shortfall"] == 1
        assert result["all_analyses"] == [qualified]
        assert result["top_result_analysis"] == qualified
    else:
        result = asyncio.run(main.execute_smart_search_internal(query, 2, main.ProgressTracker(), USER))
        assert result["successful_analyses"] == [qualified]
        assert result["top_match"] == qualified

    backend.search.assert_called_once_with(OPTIMIZED)
    model.assert_not_called()
    assert result["search_criteria"]["min_years"] == 5
    assert [row["id"] for row in result["results"]] == ["qualified"]
    assert result["total_results"] == result["analyzed_count"] == 1


async def stream_events(count):
    # Bypass only the rate limiter; consume the actual StreamingResponse frames.
    route = inspect.unwrap(main.smart_search_with_streaming)
    response = await route(request=None, query=QUERY, result_count=count, user=USER)
    assert response.media_type == "text/event-stream"
    assert response.headers["x-accel-buffering"] == "no"
    events = []
    async for frame in response.body_iterator:
        assert frame.startswith("data: ") and frame.endswith("\n\n")
        events.append(json.loads(frame[6:]))
    return events


def test_stream_reports_partial_failures_and_stably_ranks_successes(backend):
    backend.search.return_value.results = [
        hit("first", snippets=[{"text": "SQL"}, {"content": "Python"}]),
        hit("empty"),
        hit("scan", link="gs://test-bucket/scan.pdf", snippets=[{"text": "ignored"}]),
        hit("broken", snippets=[{"text": "invalid"}]),
        hit("second", snippets=[{"snippet": "SQL"}]),
    ]
    backend.score.side_effect = [analysis("First", 82), ValueError("bad evidence"), analysis("Second", 82)]
    events = asyncio.run(stream_events(5))

    backend.request.assert_called_once_with(OPTIMIZED, USER, 5)
    backend.direct.assert_called_once_with(b"synthetic", "scan.pdf", OPTIMIZED)
    assert backend.score.await_args_list == [
        call("SQL Python", OPTIMIZED, "Analyst", file_path="documents/first"),
        call("invalid", OPTIMIZED, "Analyst", file_path="documents/broken"),
        call("SQL", OPTIMIZED, "Analyst", file_path="documents/second"),
    ]
    progress = events[:-1]
    steps = [e["step"] for e in progress]
    assert steps == sorted(steps)
    assert any("SQL, Python" in e["message"] for e in progress)
    assert any(e["type"] == "warning" and "No content" in e["message"] for e in progress)
    assert any(e["type"] == "error" and "broken" in e["message"] for e in progress)
    assert any("Best match score: 94%" in e["message"] for e in progress)
    assert progress[-1]["type"] == "success"
    assert events[-1]["type"] == "final_result"
    result = events[-1]["data"]
    assert result["completed"] and result["analyzed_count"] == 3
    assert [r["id"] for r in result["results"]] == ["scan", "first", "second", "empty", "broken"]
    assert result["top_match"] == analysis("Scan", 94)
    assert result["successful_analyses"] == [r["gemini_analysis"] for r in result["results"][:3]]


def test_stream_keyword_fallback_can_complete_with_no_hits(backend):
    backend.prepare.return_value = main.create_fallback_single_query(QUERY)
    events = asyncio.run(stream_events(2))
    assert any(e["type"] == "warning" and "fallback" in e["message"] for e in events)
    assert events[-1]["type"] == "final_result"
    result = events[-1]["data"]
    assert not result["query_optimization_success"]
    assert result["results"] == [] and result["top_match"] is None
    backend.score.assert_not_awaited()


def test_stream_backend_failure_terminates_without_final_result(backend):
    backend.search.side_effect = TimeoutError("index offline")
    events = asyncio.run(stream_events(2))
    assert events[-1]["type"] == "error"
    assert "index offline" in events[-1]["message"]
    assert not any(e["type"] == "final_result" for e in events)
    backend.score.assert_not_awaited()
