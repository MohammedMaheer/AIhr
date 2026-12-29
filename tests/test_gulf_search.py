"""Cross-language strict criteria and isolated pgvector retrieval. No paid providers."""
import asyncio
import pytest
import main
from services.scorecard_cache import assessment_lock, signature
from services.assessment_context import experience_status

from search_criteria import parse_search_criteria, evaluate_criteria, _location_match
from services import gulf_search
from vps_local.profile_extractor import profile_from_text, profile_from_row, evaluate_profile
from vps_local import discovery_shim as index
from test_durable_search import queue_db  # noqa: F401
from test_folder_tag_e2e import flow, FOLDER, FOLDERS, BUCKET  # noqa: F401

AR = "محاسب في الرياض بخبرة من ٣ إلى ٥ سنوات، يجيد العربية والإنجليزية. المهارات المطلوبة: إكسل وضريبة القيمة المضافة"
EN = "Accountant in Riyadh with 3-5 years. Languages: Arabic and English. Required skills: Excel and VAT"


def test_equivalent_scoring_and_scope():
    en = "Network engineer in KSA with at least 2 years of experience. Required skills: CCNA."
    ar = "مهندس شبكات في السعودية بخبرة لا تقل عن سنتين. المهارات المطلوبة: سي سي إن إيه."
    brief = main._scoring_brief(ar, "مهندس شبكات")
    assert brief == main._scoring_brief(en, "Network Engineer") == (en, "Network engineer")
    assert main._scoring_brief(ar, "Position") == brief
    assert not main._scoring_brief(ar, "Senior network engineer")
    assert not main._scoring_brief(en + " GCC travel required.", "")
    assert not main._scoring_brief(ar + " العمر ٣٠ سنة", "")
    assert not main._scoring_brief(en.replace("CCNA", "CCNA or Cisco"), "")
    for before, after in [("CCNA", "Cisco"), ("KSA", "UAE"), ("2 years", "3 years")]:
        assert main._scoring_brief(en.replace(before, after), "") != brief
    key = signature(*brief, "bucket", "cv", "v1", "prompt")
    assert key != signature(*brief, "other", "cv", "v1", "prompt")
    assert key != signature(*brief, "bucket", "cv", "v2", "prompt")


def test_assessment_lock_serializes_only_same_worker_scope():
    async def run():
        args = (4, "bucket", "cv", ("description", "role"))
        async with assessment_lock(*args):
            assert assessment_lock(*args).locked()
            assert not assessment_lock(5, *args[1:]).locked()
            assert not assessment_lock(4, "bucket", "different", args[-1]).locked()
        assert not assessment_lock(*args).locked()
    asyncio.run(run())


def test_conflicting_dates_are_flagged_not_silently_corrected():
    assert experience_status("Analyst Sep 2025 - May 2025", None) == "date_conflict"
    assert experience_status("Analyst Sep 2025 - Present", None) == "estimated"
    assert experience_status("Analyst Sep 2024 - May 2025", 8) == "corroborated"


CV = """محاسب
الموقع الحالي: الرياض
إجمالي الخبرة: ٤ سنوات
اللغات: العربية والإنجليزية
المهارات: إكسل وضريبة القيمة المضافة"""
EN_CV = """Accountant
Current location: Riyadh
Experience: 4 years
Languages: English, Arabic
Skills: Excel, VAT"""


@pytest.mark.parametrize("english,arabic", [
    (EN, AR),
    ("Engineer in Dubai with 5 years. Required skills: Python and SQL",
     "مهندس في دبي بخبرة خمس سنوات. المهارات المطلوبة: بايثون و SQL"),
    ("Developer in Abu Dhabi with 2-4 years", "مطور في أبوظبي خبرة بين ٢ و٤ سنوات"),
    ("Sales manager in Doha with more than 4 years", "مدير مبيعات في الدوحة بخبرة أكثر من ۴ سنوات"),
    ("Developer in Jeddah with less than 3 years", "مطور في جدة خبرة أقل من ٣ سنوات"),
    ("Developer in Riyadh or Jeddah with 5 years", "مطور في الرياض أو جدة بخبرة ٥ سنوات"),
    ("Project manager in Manama with up to 4 years", "مدير مشروع في المنامة بخبرة حتى ٤ سنوات"),
    ("Engineer in Dubai with up to 3 years", "مهندس في دبي بخبرة لا تزيد عن ٣ سنوات"),
    ("Engineer in Riyadh with 3-5 years", "مهندس في الرياض خبرة لا تقل عن ٣ سنوات ولا تزيد عن ٥ سنوات"),
    ("Engineer in Riyadh with 3-5 years", "مهندس في الرياض خبرة ٣ سنوات إلى ٥ سنوات"),
    ("Developer in Riyadh with 3 years. Languages: Arabic and English",
     "مطور يتحدث العربية والإنجليزية ولديه خبرة ٣ سنوات في الرياض"),
    ("Accountant in UAE. Required skills: VAT", "محاسب في الإمارات خبرة في ضريبة القيمة المضافة"),
    ("Developer in Muscat. Required skills: Python and (SQL or Excel)",
     "مطور في مسقط، المهارات المطلوبة: بايثون و (SQL أو إكسل)"),
    ("Developer in Sharjah. Languages: English or Arabic", "مطور في الشارقة يجيد الإنجليزية أو العربية"),
])
def test_query_parity(english, arabic):
    assert gulf_search.retrieval_text(english) == english
    assert parse_search_criteria(english).to_dict() == parse_search_criteria(arabic).to_dict()


@pytest.mark.parametrize("place,city,country", [
    ("أبو ظبي", "abu dhabi", "uae"), ("دُبَيّ", "dubai", "uae"), ("العين", "al ain", "uae"),
    ("جده", "jeddah", "ksa"), ("الخُبر", "khobar", "ksa"), ("الدمام", "dammam", "ksa"),
    ("مدينة الكويت", "kuwait city", "kuwait"), ("الدوحة", "doha", "qatar"),
    ("مسقط", "muscat", "oman"), ("المنامة", "manama", "bahrain"),
])
def test_country_is_not_proof_of_city(place, city, country):
    assert parse_search_criteria("محاسب في " + place).location == city
    assert _location_match(country, city)
    assert not _location_match(city, country)


@pytest.mark.parametrize("text", [CV, EN_CV])
def test_cross_language_profiles_and_legacy_recovery(text):
    profile = profile_from_text(text)
    for query in (AR, EN):
        assert evaluate_profile(profile, parse_search_criteria(query))[1] == "exact"
    legacy = {"text": CV, "candidate_skills": ["accounting"]}
    recovered = profile_from_row(legacy)
    assert evaluate_profile(recovered, parse_search_criteria(EN))[1] == "exact"
    assert legacy == {"text": CV, "candidate_skills": ["accounting"]}


def test_scorecard_and_partial_evidence():
    card = {"hr_scorecard": {
        "candidate_overview": {"location": "الرياض، السعودية", "experience_years": "٣ سنوات و٦ أشهر",
                               "skills": ["إكسل وضريبة القيمة المضافة"]},
        "detailed_analysis": {"languages": ["العربية والإنجليزية"]},
    }}
    criteria = parse_search_criteria(EN)
    assert not evaluate_criteria(card, criteria)["misses"]
    card["hr_scorecard"]["detailed_analysis"]["languages"] = ["العربية", "الإنجليزية غير مؤكدة"]
    assert [miss["criterion"] for miss in evaluate_criteria(card, criteria)["misses"]] == ["language"]
    assert evaluate_criteria(card, parse_search_criteria("خبرة أقل من ٣٫٥ سنوات"))["misses"]


def test_not_inferred_from_script_preferences_or_age():
    text = "العمر: ٣٠ سنة\nالموقع المفضل: الرياض\nمشروع في دبي\nمستعد للانتقال إلى جدة"
    profile = profile_from_text(text)
    assert not profile["candidate_languages"] and not profile["candidate_location"]
    assert profile["candidate_years"] is None
    assert not parse_search_criteria("مطور مستعد للانتقال إلى الرياض").location
    assert not parse_search_criteria("مطور بخبرة في Python").location
    assert not parse_search_criteria("مطور في عمان").location
    assert parse_search_criteria("مطور في عُمان").location == "oman"
    assert parse_search_criteria("المهارات المطلوبة: بايثون و SQL و Excel اختياري").required_skills == ["python", "sql"]
    assert "accountant" in gulf_search.retrieval_text(AR)


@pytest.mark.parametrize("en,ar", [
    ("Accountant in UAE with 3 years of experience. Required skills: Excel and VAT.",
     "محاسب في الإمارات بخبرة ٣ سنوات. المهارات المطلوبة: إكسل وضريبة القيمة المضافة."),
    ("Network engineer in KSA with 2 years of experience. Required skills: CCNA and Cisco.",
     "مهندس شبكات في السعودية بخبرة ٢ سنوات. المهارات المطلوبة: CCNA وسيسكو."),
    ("IT infrastructure engineer in KSA with 2 years of experience. Required skills: Windows.",
     "مهندس بنية تحتية لتقنية المعلومات في السعودية بخبرة سنتين. المهارات المطلوبة: ويندوز."),
    ("Data analyst in Dubai with 2-4 years of experience. Required skills: SQL.",
     "محلل بيانات في دبي بخبرة من ٢ إلى ٤ سنوات. المهارات المطلوبة: SQL."),
    ("Software engineer in UAE with at least 2 years of experience. Required skills: Python.",
     "مهندس برمجيات في الإمارات بخبرة لا تقل عن سنتين. المهارات المطلوبة: بايثون."),
    ("Network engineer in KSA with at least 3 years of experience. Required skills: CCNA.",
     "مهندس شبكات في السعودية بخبرة لا تقل عن ٣ سنوات. المهارات المطلوبة: CCNA."),
])
def test_bilingual_embedding_input_and_criteria(en, ar):
    assert gulf_search.retrieval_text(ar).casefold() == en.casefold()
    assert parse_search_criteria(en) == parse_search_criteria(ar)


def test_distinct_contacts_refill_in_rank_order_without_merging_shared_details():
    def row(i, email="candidate@example.invalid", phone="+971 50 123 4567", bucket="one", city="Dubai"):
        return dict(id=i, score=1 - i / 20, storage_bucket=bucket,
                    text=f"{email}\n{phone}\nCurrent location: {city}\nSkills: Python\nVersion: {i}")

    pool = [row(0, city="Riyadh"), row(1), row(2, phone="00971-50-123-4567"),
            row(3, phone="+966 50 123 4567"), row(4, email="another@example.invalid"),
            row(5, bucket="two"), row(6, phone=""), row(7, phone=""),
            row(8, email="hr@example.invalid"), row(9, email="hr@example.invalid"),
            row(10, email="new@example.invalid"), row(11, email="last@example.invalid")]
    ranked = index._rank_rows(pool, "Developer in Dubai. Required skills: Python.", 10)
    assert [r["id"] for r in ranked] == [1, 3, 4, 5, 6, 7, 8, 9, 10, 11]
    assert not any("contact_key" in r for r in ranked)


@pytest.mark.parametrize("basis", ["received", "uploaded"])
def test_ten_exact_across_languages_with_higher_scoring_decoys(flow, basis):
    # Deterministic vectors isolate strict matching and ordering from model variance.
    with flow.db.get_cursor() as (cur, _):
        def insert(name, text=CV, distance=0, company=1, folder=FOLDER, tag="Finance and accounting", date="2026-04-14"):
            cur.execute("""INSERT INTO resume_embeddings
                (filename, extracted_text, embedding, storage_bucket, company_id, folder, search_tags,
                 source_received_at, source_uploaded_at, candidate_skills, profile_source)
                VALUES (%s,%s,%s::vector,%s,%s,%s,ARRAY[%s],%s,%s,ARRAY['accounting'],'legacy')""",
                (name, text, f"[1,{distance},0]", BUCKET, company, folder, tag, date, date))
        for i in range(12):
            insert(f"match-{i}", CV if i % 2 else EN_CV, (i + 1) / 10)
        insert("wrong-workspace", company=2)
        insert("wrong-folder", folder=FOLDER + "-old")
        insert("wrong-tag", tag="Data and AI")
        insert("wrong-date", date="2026-05-01")
        insert("wrong-city", CV.replace("الرياض", "جدة"))
        insert("too-senior", CV.replace("٤", "٨"))
        insert("missing-skill", CV.replace("وضريبة القيمة المضافة", ""))
        insert("missing-language", CV.replace("والإنجليزية", ""))
    filters = dict(date_basis=basis, date_from="2026-04-01", date_to="2026-04-30", tags=["Finance and accounting"])
    for query in (EN, AR):
        rows = index._vector_search(query, 10, 'company_id: ANY("1")', FOLDERS, filters)
        assert [row["filename"] for row in rows] == [f"match-{i}" for i in range(10)]
        assert all(row["criteria_profile_status"] == "exact" for row in rows)
