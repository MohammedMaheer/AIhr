"""Precision parity between indexed profiles and final scorecards."""

import pytest

from search_criteria import (
    SearchCriteria,
    apply_criteria_to_results,
    evaluate_criteria,
    parse_search_criteria,
)
from services import requirements_logic as logic
from vps_local.profile_extractor import (
    evaluate_profile,
    profile_from_analysis,
    profile_from_row,
    profile_from_text,
)


@pytest.mark.parametrize("skills,languages,missing", [
    (["Java17", "PostgreSQL"], ["English", "French"], set()),
    (["Python", "C#"], ["Arabic", "French"], set()),
    (["JavaScript", "SQL"], ["Arabic", "French"], {"skill"}),
    (["Python", "NoSQL"], ["English", "French"], {"skill"}),
    (["Python", "C#"], ["English", "Arabic"], {"language"}),
    (["Java"], ["French"], {"skill", "language"}),
])
def test_independent_boolean_groups_survive_profile_conversion(skills, languages, missing):
    criteria = parse_search_criteria(
        "Required skills: (Java and/or Python) plus (SQL or C#). "
        "Languages: (English or Arabic) and French."
    )
    analysis = {"hr_scorecard": {
        "candidate_overview": {"skills": skills},
        "detailed_analysis": {"languages": languages},
    }}
    local, status = evaluate_profile(profile_from_analysis(analysis), criteria)
    assert status == ("known_fail" if missing else "exact")
    for result in (local, evaluate_criteria(analysis, criteria)):
        assert {m["criterion"] for m in result["misses"]} == missing
        assert len(result["matches"]) + len(result["misses"]) == 2


def test_last_allowed_alternative_is_searchable_and_bound_in_order():
    terms = [f"skill{i}" for i in range(64)]
    clause = " or ".join(terms)
    expression = logic.compile_clause(clause, str.lower)
    assert logic.evaluate(expression, lambda term: term == terms[-1])
    assert not logic.evaluate(expression, lambda term: term == "absent")
    sql, params = logic.sql(expression, lambda term: ("skill = %s", [term]))
    assert params == terms
    assert sql.count("%s") == len(terms)
    assert logic.compile_clause(clause + " or extra", str.lower) is None


@pytest.mark.parametrize("depth,accepted", [(16, True), (17, False)])
def test_tree_consumers_enforce_the_same_depth_limit(depth, accepted):
    expression = {"term": "java"}
    for _ in range(depth):
        expression = {"op": "all", "items": [expression]}
    assert logic.evaluate(expression, lambda _: True) is accepted
    sql, params = logic.sql(expression, lambda term: ("skill = %s", [term]))
    assert params == (["java"] if accepted else [])
    assert ("FALSE" not in sql) is accepted
    assert ("java" in logic.label(expression)) is accepted


@pytest.mark.parametrize("query", [
    "Required skills: Python",
    "Proficient in Python",
])
def test_skill_phrasing_does_not_invent_a_city(query):
    criteria = parse_search_criteria(query)
    assert criteria.required_skills == ["python"]
    assert criteria.all_locations() == []


@pytest.mark.parametrize("query", [
    "Required skills: Python or Java or SQL",
    "Required skills: Python, Java, or SQL",
])
def test_one_of_three_skills_is_enough_for_strict_search(query):
    rows = [
        {"gemini_analysis": {"candidate_overview": {"skills": [skill]}}}
        for skill in ("Python", "Java", "SQL", "JavaScript")
    ]
    expected = rows[:3]
    apply_criteria_to_results(rows, parse_search_criteria(query), strict=True)
    assert rows == expected


@pytest.mark.parametrize("years,eligible", [
    ("4 years", True),
    ("4 years 6 months", True),
    ("5 years", False),
])
def test_exclusive_ceiling_preserves_months(years, eligible):
    criteria = parse_search_criteria("Under 5 years of experience")
    result = evaluate_criteria({"candidate_overview": {"experience_years": years}}, criteria)
    assert (not result["misses"]) is eligible


@pytest.mark.parametrize("indexed,expected", [
    (None, 6),
    (2, 2),
    (0, 0),
])
def test_runtime_fallback_only_replaces_missing_experience(indexed, expected):
    row = {"candidate_years": indexed, "text": "Experience: 6 years"}
    assert profile_from_row(row)["candidate_years"] == expected


@pytest.mark.parametrize("languages", [
    ["English (N/A)", "French"],
    "English (unknown), French",
    "English (N/A), French",
])
def test_uncertainty_stays_attached_to_the_right_language(languages):
    source = {"hr_scorecard": {"detailed_analysis": {"languages": languages}}}
    criteria = SearchCriteria(required_languages=["english", "french"])
    local, _ = evaluate_profile(profile_from_analysis(source), criteria)
    for result in (local, evaluate_criteria(source, criteria)):
        assert [m["required"] for m in result["matches"]] == ["french"]
        assert [m["required"] for m in result["misses"]] == ["english"]


@pytest.mark.parametrize("text", [
    "Current location: Chennai\nPreferred location: Dubai",
    "Preferred location: Dubai\nCurrent location: Chennai",
])
def test_preferred_location_never_overrides_current_location(text):
    profile = profile_from_text(text)
    assert profile["candidate_location"] == "chennai"
    _, status = evaluate_profile(profile, SearchCriteria(location="dubai"))
    assert status == "known_fail"


@pytest.mark.parametrize("field", [
    "tools",
    "tools_technologies",
    "tools_and_technologies",
])
def test_cached_tools_keep_finally_eligible_profiles_in_the_shortlist(field):
    # A partial skill list turns lost evidence into a known failure, not unknown.
    source = {"hr_scorecard": {
        "candidate_overview": {"skills": ["Excel"]},
        "detailed_analysis": {field: ["Python"]},
    }}
    criteria = SearchCriteria(required_skills=["python"])
    assert not evaluate_criteria(source, criteria)["misses"]
    _, status = evaluate_profile(profile_from_analysis(source), criteria)
    assert status == "exact"


@pytest.mark.parametrize("prefix", ["Age: 32 years", "32 years old", "Aged 32 years"])
def test_age_is_not_work_experience(prefix):
    row = {"extracted_text": prefix + "\nProfessional experience: 4 years 6 months"}
    assert profile_from_row(row)["candidate_years"] == 4.5


@pytest.mark.parametrize("query,lower,upper,operator", [
    ("Between 2.5 and 4.5 years", 2.5, 4.5, "<="),
    ("Under 4.5 years", None, 4.5, "<"),
    ("At most 4.5 years", None, 4.5, "<="),
])
def test_fractional_experience_sql_and_scorecards_agree(query, lower, upper, operator):
    from vps_local.discovery_shim import _criteria_sql_where
    criteria = parse_search_criteria(query)
    assert (criteria.min_years, criteria.max_years) == (lower, upper)
    sql, values = _criteria_sql_where(criteria)
    assert f"candidate_years {operator} %s" in sql
    assert values == [n for n in (lower, upper) if n is not None]
    result = evaluate_criteria({"candidate_overview": {"experience_years": 4.5}}, criteria)
    assert bool(result["misses"]) == (operator == "<")


def test_current_location_takes_priority_over_header_and_preferences():
    assert not profile_from_text("Preferred location: Dubai")["candidate_location"]
    row = {"text": "Dubai, UAE\nCurrent location: Chennai", "candidate_location": "Dubai"}
    assert profile_from_row(row)["candidate_location"] == "chennai"


@pytest.mark.parametrize("wrapper", ["analysis_json", "scorecard", "hr_scorecard", None])
def test_profile_preserves_wrapped_and_direct_overview(wrapper):
    data = {"candidate_overview": {"experience_years": "3 years", "skills": ["Java"]}}
    profile = profile_from_analysis({wrapper: data} if wrapper else data)
    assert profile["candidate_years"] == 3
    assert "java" in profile["candidate_skills"]


@pytest.mark.parametrize("phrase,exclusive", [
    ("over 5 years", True), ("more than five years", True),
    ("> 5 years", True), ("greater than 5 years", True),
    (">= 5 years", False), ("5+ years", False), ("minimum five years", False),
])
def test_experience_lower_bound_agrees_across_search_stages(phrase, exclusive):
    from vps_local.discovery_shim import _criteria_sql_where
    criteria = parse_search_criteria(phrase)
    assert criteria.min_years == 5 and criteria.min_years_exclusive is exclusive
    sql, values = _criteria_sql_where(criteria)
    assert ("candidate_years > %s" if exclusive else "candidate_years >= %s") in sql
    assert values == [5]
    for years, eligible in [(4.9, False), (5, not exclusive), (5.1, True)]:
        _, status = evaluate_profile({"candidate_years": years}, criteria)
        assert (status == 'exact') is eligible
        ev = evaluate_criteria({"candidate_overview": {"experience_years": years}}, criteria)
        assert bool(ev["misses"]) != eligible


@pytest.mark.parametrize("clause", [
    "Python, SQL, AWS preferred", "Python and SQL, AWS is a plus",
    "Python and SQL and AWS preferred", "Python, AWS optional, SQL",
    "Python, SQL, Power BI nice-to-have",
])
def test_optional_skills_do_not_exclude_otherwise_exact_candidates(clause):
    criteria = parse_search_criteria("Required skills: " + clause + ".")
    assert criteria.required_skills == ["python", "sql"]
    for skills, passed in [(["Python", "SQL"], True), (["Python", "AWS"], False)]:
        _, status = evaluate_profile({"candidate_skills": skills}, criteria)
        assert (status == 'exact') is passed


def test_optional_tail_keeps_boolean_groups_and_ceiling():
    query = "No more than 5 years. Required skills: (Java or Python) and SQL, AWS preferred."
    criteria = parse_search_criteria(query)
    assert criteria.min_years is None and criteria.max_years == 5
    for skills, passed in [(["Java", "SQL"], True), (["Python", "SQL"], True), (["AWS", "SQL"], False)]:
        _, status = evaluate_profile({"candidate_skills": skills, "candidate_years": 5}, criteria)
        assert (status == 'exact') is passed


def test_prefilter_reuses_criteria_and_only_scans_for_unindexed_skills(monkeypatch):
    from unittest.mock import Mock
    from vps_local import discovery_shim, profile_extractor

    terms = Mock(wraps=profile_extractor._skill_pattern)
    monkeypatch.setattr(profile_extractor, '_skill_pattern', terms)
    parser = Mock(side_effect=AssertionError('Reparsed criteria'))
    monkeypatch.setattr(discovery_shim, 'parse_search_criteria', parser)
    criteria = parse_search_criteria('Required skills: Python and SQL')
    rows = [{'id': 'one', 'candidate_skills': ['Python'], 'text': 'PostgreSQL'}]
    results = discovery_shim._rank_rows(rows, 'analyst', 1, criteria=criteria)
    assert results[0]['criteria_profile_status'] == 'exact'
    terms.assert_called_once_with('sql')
