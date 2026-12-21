"""Local-only suggestions; never substitute them for verified exact results."""
import math
import re
import threading

from search_criteria import evaluate_criteria, parse_search_criteria
from services.resume_folders import source_in_folders
from vps_local.profile_extractor import profile_from_row, profile_to_analysis

_slots = threading.BoundedSemaphore(2)

def search(query, count, tenant_filter, folders, filters, *, near_only=False):
    if not _slots.acquire(blocking=False):
        raise RuntimeError('Similar profile search is busy')
    try:
        return _search(query, count, tenant_filter, folders, filters, near_only=near_only)
    finally:
        _slots.release()


def _search(query, count, tenant_filter, folders, filters, *, near_only=False):
    from vps_local.discovery_shim import _vector_search

    criteria = parse_search_criteria(query)
    if near_only and criteria.is_empty():
        return []
    # Only this explicit preview bypasses qualification preselection. SQL still
    # applies the unchanged tenant/folder/tag/date scope before vector ranking.
    pool = _vector_search(query, min(100, max(count * 5, 25)), tenant_filter,
                          folders, filters, criteria_query='', profile_preview=True)
    suggestions, seen = [], set()
    for row in pool:
        filename, bucket = row.get('filename') or '', row.get('storage_bucket') or ''
        if not filename or any(c in filename for c in '/\\') or filename in ('.', '..') or not bucket:
            continue
        key = '/'.join(part for part in (row.get('folder') or '', filename) if part)
        uri = f'gs://{bucket}/{key}'
        if uri in seen or (folders and not source_in_folders(uri, folders)):
            continue
        profile = profile_from_row(row, required_skills=criteria.required_skills)
        evaluation = evaluate_criteria(profile_to_analysis(profile), criteria)
        misses = evaluation.get('misses') or []
        similarity = float(row.get('score') or 0)
        if not math.isfinite(similarity):
            similarity = 0
        if near_only:
            # A supplemental result needs evidence on both sides: an actual
            # gap and a shared skill or role, not just a shared city or tenure.
            if not misses or similarity <= 0:
                continue
            matched_skill = any(m['criterion'] == 'skill' for m in evaluation['matches'])
            if not matched_skill and not _shared_role(query, row.get('text') or ''):
                continue
        years = profile.get('candidate_years')
        distance = 0
        if criteria.min_years is not None or criteria.max_years is not None:
            if years is None:
                distance = math.inf
            else:
                if criteria.min_years is not None:
                    distance += max(0, criteria.min_years - years)
                if criteria.max_years is not None:
                    distance += max(0, years - criteria.max_years)
        suggestions.append({
            'id': str(row['id']), 'file_path': uri,
            'file_name': re.sub(r'^(?:graph_[a-f0-9]{12,64}_|[a-f0-9]{24,64}_)', '', filename, flags=re.I),
            'experience_years': profile.get('candidate_years'),
            'location': profile.get('candidate_location') or '',
            'skills': (profile.get('candidate_skills') or [])[:30],
            'matched_criteria': evaluation.get('matches') or [],
            'unmet_criteria': misses,
            'verification': 'indexed_profile_only',
            '_rank': (len(misses), distance, -similarity),
        })
        seen.add(uri)
    suggestions.sort(key=lambda row: row['_rank'])
    results = suggestions[:count]
    for result in results:
        result.pop('_rank')
    return results


_ROLE_TERMS = re.compile(
    r'(?:(?P<domain>\b[\w+#./-]+)\s+)?\b(?P<title>developer|engineer|analyst|designer|architect|consultant|recruiter|accountant|'
    r'specialist|technician|manager|coordinator|administrator|nurse|auditor|scientist|'
    r'programmer|marketer|teacher|officer|supervisor|director|pharmacist|lawyer|assistant)s?\b',
    re.I,
)
_GENERIC_PREFIXES = frozenset(
    'a an the for as any hiring seeking need find senior junior lead principal experienced staff '
    'looking expert certified professional talented mid-level entry-level and or'.split()
)


def _shared_role(query, text):
    # Keep the specialty with the title. A civil engineer isn't evidence
    # of network engineering when the required network skills are absent.
    for match in _ROLE_TERMS.finditer(query):
        domain = (match['domain'] or '').lower()
        title = match['title'].lower()
        prefix = ''
        if domain and domain not in _GENERIC_PREFIXES and not domain.isnumeric():
            prefix = re.escape(domain) + r'[\s-]+'
        if re.search(r'\b' + prefix + title + r's?\b', text, re.I):
            return True
    return False
