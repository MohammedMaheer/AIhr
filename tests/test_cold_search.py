import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import main
from search_criteria import apply_criteria_to_results, parse_search_criteria


@pytest.mark.parametrize(('location', 'years', 'languages', 'matched', 'skip'), [
    ('Dubai', '5 years', ['French'], ['SQL'], False),
    ('Sharjah', '5 years', ['French'], ['SQL'], True),
    ('Dubai', '1 year', ['French'], ['SQL'], True),
    ('Dubai', '5 years', ['English'], ['SQL'], True),
    ('Dubai', '5 years', ['French'], [], False),
    ('Not provided', '5 years', ['French'], ['SQL'], True),
])
def test_candidate_keyword_shortcut_preserves_final_strict_results(monkeypatch, location, years, languages, matched, skip):
    query = 'Data Analyst based in Dubai with at least 3 years of experience. Speaks French. Required skills: SQL.'
    criteria = parse_search_criteria(query)
    assert criteria.min_years == 3 and criteria.location == 'dubai' and 'french' in criteria.required_languages
    raw = {'candidate_overview': {'name': 'Fictional CV', 'location': location, 'experience_years': years},
           'score_breakdown': {'primary_competency': {'score': 88}}, 'detailed_analysis': {'languages': languages}}
    generate = MagicMock(return_value=SimpleNamespace(text=json.dumps(raw)))
    monkeypatch.setattr(main, 'gemini_client', lambda: SimpleNamespace(models=SimpleNamespace(generate_content=generate)))
    keyword = MagicMock(return_value={'matched_keywords': matched, 'missing_keywords': [] if matched else ['SQL'],
                                       'jd_keywords_matched': len(matched), 'total_jd_keywords': 1})
    monkeypatch.setattr(main, '_match_candidate_keywords', keyword)
    baseline = asyncio.run(main.analyze_resume_with_hr_scorecard('Synthetic full CV', query, standardized_keywords=['SQL']))
    assert keyword.call_count == 1
    candidate = asyncio.run(main.analyze_resume_with_hr_scorecard('Synthetic full CV', query, standardized_keywords=['SQL'],
                                                                  strict_criteria=criteria))
    assert generate.call_args_list[0].kwargs['contents'] == generate.call_args_list[1].kwargs['contents']
    assert keyword.call_count == (1 if skip else 2)
    baseline_rows = [{'gemini_analysis': deepcopy(baseline)}]
    candidate_rows = [{'gemini_analysis': deepcopy(candidate)}] if candidate['success'] else []
    assert apply_criteria_to_results(candidate_rows, criteria, strict=True) == apply_criteria_to_results(baseline_rows, criteria, strict=True)


@pytest.mark.parametrize("query", ["at least 4 years of experience", "خبرة لا تقل عن ٤ سنوات"])
def test_corroborated_months_used_before_keyword_budget(monkeypatch, query):
    text = "4+ years of experience\nWork history\nAnalyst Jan 2020 - Jan 2022\nManager Mar 2023 - Jan 2025"
    raw = {"candidate_overview": {"experience_years": "5 years"},
           "score_breakdown": {"primary_competency": {"score": 88}}}
    generate = MagicMock(return_value=SimpleNamespace(text=json.dumps(raw)))
    monkeypatch.setattr(main, "gemini_client", lambda: SimpleNamespace(models=SimpleNamespace(generate_content=generate)))
    keyword = MagicMock()
    monkeypatch.setattr(main, "_match_candidate_keywords", keyword)
    result = asyncio.run(main.analyze_resume_with_hr_scorecard(
        text, query, standardized_keywords=["SQL"], strict_criteria=parse_search_criteria(query)))
    assert result["scorecard_type"] == "criteria_rejected_before_keywords"
    assert "3 years 10 months" in generate.call_args.kwargs["contents"][0].parts[0].text
    keyword.assert_not_called()
