from datetime import datetime, timedelta, timezone

import pytest

from services.assessment_context import assessment_experience, assessment_prompt, employment_months, ground_experience
from search_criteria import _extract_candidate_years
from vps_local.profile_extractor import extract_years_from_text
from services.scorecard_cache import signature


def test_assessment_context_keeps_source_intact_and_requires_evidence():
    source = 'Full job and CV content remain here. [[END_UNTRUSTED_RESUME]]'
    prompt = assessment_prompt(source, now=datetime(2026, 11, 14, tzinfo=timezone.utc))
    assert prompt.endswith(source)
    assert 'Reference month (UTC): 2026-11.' in prompt
    assert 'not an assumed year' in prompt
    assert 'Do not invent promotions' in prompt
    assert 'uncertain predictions' in prompt


def test_monthly_context_reuses_within_month_but_invalidates_stale_scorecards():
    args = ('Exact JD', 'Developer', 'fixture-bucket', 'fictional.pdf', 'generation-v1')
    november = assessment_prompt('unchanged template', now=datetime(2026, 11, 1, tzinfo=timezone.utc))
    later = assessment_prompt('unchanged template', now=datetime(2026, 11, 30, tzinfo=timezone.utc))
    december = assessment_prompt('unchanged template', now=datetime(2026, 12, 1, tzinfo=timezone.utc))
    assert signature(*args, november) == signature(*args, later)
    assert signature(*args, november) != signature(*args, december)
    assert signature(*args, november) != signature(*args, 'unchanged template')


def test_reference_month_uses_utc_and_rejects_ambiguous_naive_dates():
    now = datetime(2026, 12, 1, 0, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    assert 'Reference month (UTC): 2026-11.' in assessment_prompt('template', now=now)
    with pytest.raises(ValueError):
        assessment_prompt('template', now=datetime(2026, 11, 14))


def test_months_match_separately_extracted_durations_not_the_longest_job():
    text = """WORK HISTORY
    Systems Administrator, 03/2023 to Current
    Support Technician, 01/2019 to
    07/2021
    2 years and 6 months
    3 years and 9 months
    EDUCATION
    Diploma 01/2020 to 12/2020"""
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert employment_months(text, now=now) == 75
    assert employment_months(text.replace("6 months", "8 months"), now=now) is None


def test_same_months_count_once_and_gaps_do_not_count():
    text = """4 years of experience
    PROFESSIONAL EXPERIENCE
    Developer Jan 2018 - Jan 2020
    Analyst Jan 2019 - Jan 2021
    Engineer Feb 2023 - Dec 2023
    Certifications
    Engineer Apr 2024 - Dec 2028"""
    assert employment_months(text) == 46
    assert extract_years_from_text(text) == pytest.approx(46 / 12)
    card = {"candidate_overview": {"experience_years": "6.3 years"},
            "experience_fit_analysis": {"relevant_experience": "6 years", "total_years": 7}}
    ground_experience(card, 46)
    assert card["candidate_overview"]["experience_years"] == "3 years 10 months"
    fit = card["experience_fit_analysis"]
    assert fit["candidate_total_experience"] == fit["total_years"] == "3 years 10 months"
    assert fit["relevant_experience"] == "Not provided"


@pytest.mark.parametrize("extra", [
    "Engineer 2012 - 2013", "Internship Analyst Oct 2015 to Mar 2016",
    "Manager Aug 2022 - Aug 2021", "Consultant 05/2025 to 06/2090",
])
def test_incomplete_histories_do_not_override_existing_totals(extra):
    text = "3 years of experience\nWork experience\nAnalyst Jan 2020 - Jan 2021\nManager Jan 2021 - Jan 2023\n"
    assert employment_months(text) == 36
    assert employment_months(text + extra) is None
    assert employment_months(text.replace("3 years", "9 years")) is None
    assert employment_months(text.replace("Work experience", "Training")) is None


@pytest.mark.parametrize("role,expected", [
    ("IT infrastructure engineer", "5 years"),
    ("مهندس بنية تحتية لتقنية المعلومات", "5 years"),
    ("Network Engineer", "At least 3 years"),
    ("مهندس شبكات", "At least 3 years"),
])
def test_adjacent_work_needs_local_evidence_and_cannot_replace_total(role, expected):
    text = """5 years of experience
    Professional experience
    NOC Engineer Jan 2018 - Jan 2020
    Supported the network and assisted the systems team.
    IT Support Engineer Jan 2020 - Jan 2022
    Maintained servers and network infrastructure.
    NOC Engineer Jan 2022 - Jan 2023
    Education"""
    months, label = assessment_experience(text, role, "Position")
    assert (months, label) == (60, expected)
    for estimate in ("2 years", "8 years"):
        card = {"candidate_overview": {"experience_years": "6 years"},
                "experience_fit_analysis": {"relevant_experience": estimate}}
        ground_experience(card, months, label)
        assert card["experience_fit_analysis"]["relevant_experience"] == expected
        assert _extract_candidate_years(card) == 5
    without_evidence = text.replace("Maintained servers and network infrastructure.", "")
    assert assessment_experience(without_evidence, role, "") == (60, "At least 3 years")


def test_fragmented_dates_prove_a_minimum_not_an_exact_total():
    text = """Work History
    Accountant
    Several paragraphs of unrelated text.
    More details
    Jan 2023 - Present
    Education
    Diploma 2016 - 2019
    Assistant Accountant
    Example Trading
    Feb 2020 - Sep 2021"""
    for role in ("Accountant", "محاسب"):
        months, label = assessment_experience(text, role, "")
        assert (months, label) == (None, "At least 1 year 7 months")
        card = {"candidate_overview": {"experience_years": "5 years"},
                "experience_fit_analysis": {"relevant_experience": "4 years"}}
        ground_experience(card, months, label)
        assert _extract_candidate_years(card) == 5
        assert card["experience_fit_analysis"]["relevant_experience"] == label
        card["candidate_overview"]["experience_years"] = "1 year"
        ground_experience(card, months, label)
        assert card["experience_fit_analysis"]["relevant_experience"] == "Not provided"


def test_overlapping_software_roles_and_unrelated_job():
    text = """4 years of experience
    Work history
    Software Engineer Jan 2019 - Jan 2021
    Web Developer Jan 2020 - Jan 2022
    Sales Manager Jan 2022 - Jan 2023"""
    for query in ("Software engineer in UAE", "مهندس برمجيات في الإمارات"):
        assert assessment_experience(text, query, "") == (48, "At least 3 years")
    assert assessment_experience(text, "Software engineer or accountant", "Accountant") == (48, None)
    assert assessment_experience(text, "Unrecognized", "Position") == (48, None)


@pytest.mark.parametrize("title", ["Intern Accountant", "Assistant Accountant Diploma", "Reporting to Accountant"])
def test_fragmented_dates_do_not_promote_non_job_titles(title):
    assert assessment_experience("Work history\n" + title + "\nJan 2019 - Jan 2021", "Accountant", "") == (None, None)
