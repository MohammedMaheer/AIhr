"""Exercise management and recruiter routes over ASGI without startup or live services."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from fastapi.testclient import TestClient

import main


@pytest.fixture
def api(monkeypatch):
    actor = {'id': 7, 'user_type': 'tenant_admin', 'company': {'company_id': 41}}
    db = MagicMock()
    db.verify_session.return_value = actor
    cursor = Mock()
    db.get_cursor.return_value.__enter__.return_value = (cursor, None)
    bucket = Mock(return_value='synthetic-bucket')
    datastore = Mock(return_value='synthetic-index')
    monkeypatch.setattr(main, 'get_db_manager', lambda: db)
    monkeypatch.setattr(main, 'create_company_gcs_bucket', bucket)
    monkeypatch.setattr(main, 'create_company_datastore', datastore)
    monkeypatch.setattr(main, 'PROJECT_ID', 'synthetic-project')
    monkeypatch.setattr(main, 'LOCATION', 'synthetic-region')

    # Do not enter TestClient's lifespan: startup initializes external services.
    client = TestClient(main.app, base_url='https://testserver')
    client.cookies.set('session_token', 'synthetic-session')
    client.cookies.set('csrf_token', 'synthetic-csrf')
    client.headers['X-CSRF-Token'] = 'synthetic-csrf'
    try:
        yield SimpleNamespace(client=client, db=db, actor=actor, cursor=cursor,
                              bucket=bucket, datastore=datastore)
    finally:
        client.close()


@pytest.fixture
def root(api):
    api.actor.update(user_type='super_admin', company=None)
    return api


def test_create_company_provisions_only_after_insert(root):
    root.db.create_tenant_company.return_value = 41
    form = {'company_code': 'demo', 'company_name': 'Demo', 'max_searches': '250'}
    response = root.client.post('/api/companies', data=form)
    assert response.status_code == 200
    assert response.json() == {'success': True, 'company_id': 41}
    root.db.create_tenant_company.assert_called_once_with(
        company_name='Demo', company_code='demo', created_by=7, subscription_plan='basic',
        max_users=10, max_resumes=1000, max_searches=250)
    root.bucket.assert_called_once_with('demo')
    root.datastore.assert_called_once_with('demo', 'synthetic-project', 'synthetic-region')
    root.db.update_company_resources.assert_called_once_with(41, 'synthetic-bucket', 'synthetic-index')


def test_duplicate_company_does_not_provision(root):
    root.db.create_tenant_company.side_effect = ValueError('Duplicate company code')
    response = root.client.post('/api/companies', data={'company_code': 'demo', 'company_name': 'Demo'})
    assert response.status_code == 400
    assert response.json()['detail'] == 'Duplicate company code'
    root.bucket.assert_not_called()
    root.datastore.assert_not_called()
    root.db.update_company_resources.assert_not_called()


@pytest.mark.parametrize('action', ['set-resources', 'provision-resources'])
def test_resource_changes_require_super_admin_and_existing_company(api, action):
    url = f'/api/companies/41/{action}'
    assert api.client.post(url).status_code == 403
    api.db.get_company_by_id.assert_not_called()
    api.actor.update(user_type='super_admin', company=None)
    api.db.get_company_by_id.return_value = None
    assert api.client.post(url).status_code == 404
    api.bucket.assert_not_called()
    api.datastore.assert_not_called()
    api.db.update_company_resources.assert_not_called()


def test_manual_bucket_change_returns_refreshed_pair(root):
    root.db.get_company_by_id.side_effect = [
        {'datastore_id': 'existing'}, {'gcs_bucket_name': 'new', 'datastore_id': 'existing'}]
    response = root.client.post('/api/companies/41/set-resources', data={'gcs_bucket_name': 'new'})
    assert response.status_code == 200
    assert response.json() == {'success': True, 'company_id': 41,
                               'gcs_bucket_name': 'new', 'datastore_id': 'existing'}
    root.db.update_company_resources.assert_called_once_with(41, 'new', None)
    root.bucket.assert_not_called()
    root.datastore.assert_not_called()


def test_provision_requires_company_code(root):
    root.db.get_company_by_id.return_value = {'id': 41}
    response = root.client.post('/api/companies/41/provision-resources')
    assert response.status_code == 400
    assert 'company_code' in response.json()['detail']
    root.bucket.assert_not_called()
    root.datastore.assert_not_called()
    root.db.update_company_resources.assert_not_called()


def test_provision_fills_missing_index_then_becomes_noop(root):
    company = {'company_code': 'demo', 'gcs_bucket_name': 'existing'}
    root.db.get_company_by_id.return_value = company
    url = '/api/companies/41/provision-resources'
    first = root.client.post(url)
    assert first.status_code == 200
    assert first.json()['datastore_action'] == 'created'
    assert first.json()['bucket_action'] == 'kept'
    company['datastore_id'] = first.json()['datastore_id']
    second = root.client.post(url)
    assert second.status_code == 200
    assert second.json()['success'] is True
    assert second.json()['datastore_action'] == 'kept'
    root.bucket.assert_not_called()
    root.datastore.assert_called_once_with('demo', 'synthetic-project', 'synthetic-region')
    root.db.update_company_resources.assert_called_once_with(41, 'existing', 'synthetic-index')


@pytest.mark.parametrize('failed,bucket,index', [
    ('bucket', 'old-bucket', 'synthetic-index'),
    ('datastore', 'synthetic-bucket', 'old-index'),
])
def test_forced_provision_preserves_failed_resource_and_saves_other(root, failed, bucket, index):
    root.db.get_company_by_id.return_value = {
        'company_code': 'demo', 'gcs_bucket_name': 'old-bucket', 'datastore_id': 'old-index'}
    getattr(root, failed).side_effect = RuntimeError('unavailable')
    response = root.client.post('/api/companies/41/provision-resources', data={'force': 'true'})
    assert response.status_code == 200
    body = response.json()
    assert body['success'] is False
    assert body['errors'] == [f'{failed}: unavailable']
    assert body['gcs_bucket_name'] == bucket
    assert body['datastore_id'] == index
    root.db.update_company_resources.assert_called_once_with(41, bucket, index)


@pytest.mark.parametrize('form,status', [({}, 400), ({'max_searches': 0}, 422),
                                         ({'max_searches': 1000000001}, 422)])
def test_company_invalid_patch_never_writes(root, form, status):
    assert root.client.put('/api/companies/41', data=form).status_code == status
    root.db.get_cursor.assert_not_called()


def test_company_update_preserves_false_and_binds_only_supplied_fields(root):
    root.cursor.rowcount = 1
    response = root.client.put('/api/companies/41', data={'company_name': "Demo's", 'is_active': 'false'})
    assert response.status_code == 200
    assert response.json() == {'success': True, 'updated': ['company_name', 'is_active']}
    sql, params = root.cursor.execute.call_args.args
    assert "Demo's" not in sql
    assert 'WHERE id = %s' in sql
    assert params == ["Demo's", False, 41]


def test_company_update_distinguishes_missing_row_from_storage_failure(root):
    root.cursor.rowcount = 0
    url = '/api/companies/41'
    assert root.client.put(url, data={'max_users': 5}).status_code == 404
    root.cursor.execute.side_effect = RuntimeError('internal-storage-marker')
    response = root.client.put(url, data={'max_users': 5})
    assert response.status_code == 500
    assert 'internal-storage-marker' not in response.text


@pytest.mark.parametrize('role,company,status', [
    ('tenant_user', 41, 200), ('tenant_admin', 41, 403), ('tenant_user', 42, 403),
    ('super_admin', 41, 403), ('tenant_user', 'invalid', 422),
])
def test_tenant_admin_can_only_create_local_recruiters(api, role, company, status):
    form = {'email': 'test@example.invalid', 'password': 'synthetic-only', 'full_name': 'Test User',
            'user_type': role, 'company_id': company}
    api.db.create_user.return_value = 13
    response = api.client.post('/api/users', data=form)
    assert response.status_code == status
    if status == 200:
        assert response.json() == {'success': True, 'user_id': 13}
        api.db.create_user.assert_called_once_with(**form, created_by=7)
    else:
        api.db.create_user.assert_not_called()


def test_user_directory_scopes_by_role_and_obscures_db_failures(api):
    api.db.get_company_users.return_value = [{'id': 13}]
    api.db.get_all_users.return_value = [{'id': 13}, {'id': 17}]
    api.actor['user_type'] = 'tenant_user'
    assert api.client.get('/api/users').status_code == 403
    api.actor['user_type'] = 'tenant_admin'
    assert api.client.get('/api/users').json() == {'users': [{'id': 13}]}
    assert api.client.get('/api/companies/42/users').status_code == 403
    api.db.get_company_users.assert_called_once_with(41)
    api.db.get_all_users.assert_not_called()
    api.actor.update(user_type='super_admin', company=None)
    assert api.client.get('/api/users').json() == {'users': [{'id': 13}, {'id': 17}]}
    api.db.get_all_users.side_effect = RuntimeError('internal-directory-marker')
    response = api.client.get('/api/users')
    assert response.status_code == 500
    assert 'internal-directory-marker' not in response.text


@pytest.fixture
def member(api):
    api.db.get_user_by_id.return_value = {'id': 13, 'user_type': 'tenant_user'}
    api.db.get_company_users.return_value = [{'id': 13}]
    return api


@pytest.mark.parametrize('method', ['PUT', 'DELETE'])
@pytest.mark.parametrize('target,status', [('missing', 404), ('other_company', 403), ('super_admin', 403)])
def test_tenant_admin_cannot_modify_protected_accounts(member, method, target, status):
    if target == 'missing':
        member.db.get_user_by_id.return_value = None
    elif target == 'other_company':
        member.db.get_company_users.return_value = [{'id': 17}]
    else:
        member.db.get_user_by_id.return_value['user_type'] = 'super_admin'
    response = member.client.request(method, '/api/users/13', data={'new_password': 'synthetic-only'})
    assert response.status_code == status
    member.db.update_user.assert_not_called()
    member.db.change_password.assert_not_called()
    member.db.delete_user.assert_not_called()


@pytest.mark.parametrize('form,status,detail', [
    ({'user_type': 'super_admin'}, 403, 'Cannot promote to super_admin'),
    ({'user_type': 'unknown'}, 400, 'Invalid user_type'),
    ({'full_name': 'Changed', 'new_password': 'short'}, 400, 'Password must be at least 8 characters'),
    ({'full_name': '   '}, 400, 'No changes provided'),
])
def test_invalid_user_updates_are_rejected_before_any_write(member, form, status, detail):
    response = member.client.put('/api/users/13', data=form)
    assert response.status_code == status
    assert response.json()['detail'] == detail
    member.db.update_user.assert_not_called()
    member.db.change_password.assert_not_called()


def test_member_update_normalizes_profile_and_keeps_password_separate(member):
    response = member.client.put('/api/users/13', data={
        'full_name': '  Sample User  ', 'email': ' Demo@Example.invalid ', 'is_active': 'off',
        'new_password': 'synthetic-only', 'company_id': '42'})
    assert response.status_code == 200
    assert response.json() == {'success': True, 'user_id': 13}
    member.db.get_company_users.assert_called_once_with(41)
    member.db.update_user.assert_called_once_with(13, {
        'full_name': 'Sample User', 'email': 'demo@example.invalid', 'is_active': False}, 7)
    member.db.change_password.assert_called_once_with(13, 'synthetic-only')


def test_failed_profile_update_does_not_reset_password(member):
    member.db.update_user.side_effect = ValueError('Duplicate email')
    response = member.client.put('/api/users/13', data={
        'email': 'duplicate@example.invalid', 'new_password': 'synthetic-only'})
    assert response.status_code == 400
    assert response.json()['detail'] == 'Duplicate email'
    member.db.change_password.assert_not_called()


def test_even_super_admin_cannot_self_delete(root):
    response = root.client.delete('/api/users/7')
    assert response.status_code == 400
    assert 'own account' in response.json()['detail']
    root.db.delete_user.assert_not_called()


@pytest.mark.parametrize('deleted,status', [(True, 200), (False, 404)])
def test_delete_member_reports_disappearing_row(member, deleted, status):
    member.db.delete_user.return_value = deleted
    response = member.client.delete('/api/users/13')
    assert response.status_code == status
    member.db.get_company_users.assert_called_once_with(41)
    member.db.delete_user.assert_called_once_with(13, 7)
    if deleted:
        assert response.json() == {'success': True, 'user_id': 13}


@pytest.fixture
def dashboard(api):
    api.db.get_candidate_action_stats.return_value = {'shortlisted': 3}
    api.db.get_user_search_stats.return_value = {'total_searches': 2}
    api.db.get_trending_skills.return_value = ['Python']
    api.db.get_company_stats.return_value = {
        'max_resumes': 3, 'total_resumes': 1, 'max_searches': 10, 'total_searches': 14,
        'total_users': 4, 'max_users': 6, 'subscription_plan': 'team'}
    api.cursor.fetchone.return_value = {'total_searches': '2', 'total_users': 4, 'total_candidates': None}
    return api


def test_admin_and_recruiter_see_same_capped_quota_but_personal_activity(dashboard):
    api = dashboard
    expected = {
        'resumes': {'current': 1, 'maximum': 3, 'usage_percent': 33.3},
        'searches': {'current': 14, 'maximum': 10, 'usage_percent': 100},
        'users': {'current': 4, 'maximum': 6}, 'subscription_plan': 'team'}
    assert api.client.get('/api/company-resource-usage').json() == {
        'success': True, 'resource_usage': expected}
    api.actor['user_type'] = 'tenant_user'
    assert api.client.get('/api/company-resource-usage').status_code == 403
    response = api.client.get('/api/dashboard-stats')
    assert response.status_code == 200
    body = response.json()
    assert body['resource_usage'] == expected
    assert body['activity_stats'] == {'total_searches': 2, 'total_users': 4, 'total_candidates': 0,
                                      'total_companies': 0, 'total_resumes': 0}
    api.db.get_candidate_action_stats.assert_called_once_with(7, 41)
    api.db.get_user_search_stats.assert_called_once_with(7, 41)
    api.db.get_trending_skills.assert_called_once_with(41)
    sql, params = api.cursor.execute.call_args.args
    assert sql.count('created_by_user_id = %s') == 2
    assert params == (41, 7, 41, 41, 7, 41)


def test_global_dashboard_omits_tenant_quotas(dashboard):
    dashboard.actor.update(user_type='super_admin', company=None)
    dashboard.cursor.fetchone.return_value = {'total_companies': 5, 'total_searches': 80}
    response = dashboard.client.get('/api/dashboard-stats')
    assert response.status_code == 200
    assert response.json()['activity_stats']['total_companies'] == 5
    assert response.json()['resource_usage'] is None
    dashboard.db.get_company_stats.assert_not_called()
    dashboard.db.get_trending_skills.assert_called_once_with(None)
    assert 'tenant_companies' in dashboard.cursor.execute.call_args.args[0]


def test_optional_dashboard_failures_preserve_recruiting_metrics(dashboard):
    dashboard.db.get_company_stats.side_effect = RuntimeError('quota unavailable')
    dashboard.cursor.execute.side_effect = RuntimeError('counts unavailable')
    response = dashboard.client.get('/api/dashboard-stats')
    assert response.status_code == 200
    body = response.json()
    assert body['resource_usage'] is None
    assert body['activity_stats']['total_searches'] == 0
    assert body['candidate_stats'] == {'shortlisted': 3}
    assert body['search_stats'] == {'total_searches': 2}
    assert body['trending_skills'] == ['Python']


def test_core_dashboard_failure_is_not_an_empty_success(dashboard):
    dashboard.db.get_candidate_action_stats.side_effect = RuntimeError('unavailable')
    response = dashboard.client.get('/api/dashboard-stats')
    assert response.status_code == 500
    assert 'Failed to get dashboard stats' in response.json()['detail']


@pytest.mark.parametrize('route', ['/api/company-stats', '/api/company-resource-usage'])
def test_company_metrics_require_context_even_for_super_admin(root, route):
    response = root.client.get(route)
    assert response.status_code == 400
    assert response.json()['detail'] == 'No company associated with user'
    root.db.get_company_stats.assert_not_called()


def test_company_stats_ignore_requested_company_and_hide_db_error(api):
    url = '/api/company-stats?company_id=42'
    api.db.get_company_stats.return_value = {'total_users': 5}
    assert api.client.get(url).json() == {'stats': {'total_users': 5}}
    api.db.get_company_stats.assert_called_once_with(41)
    api.db.get_company_stats.side_effect = RuntimeError('private-stats-marker')
    response = api.client.get(url)
    assert response.status_code == 500
    assert 'private-stats-marker' not in response.text


@pytest.mark.parametrize('requested,expected', [(0, 1), (2000, 1000)])
def test_candidate_drilldown_normalizes_status_and_bounds_query(api, requested, expected):
    when = datetime(2025, 1, 2, 10, tzinfo=timezone.utc)
    api.db.get_candidates_by_action.return_value = [
        {'search_result_id': 12, 'actioned_created_at': when, 'match_score': '91.5', 'internal': 'hidden'}]
    response = api.client.get('/api/candidates-by-status', params={'status': ' Hired ', 'limit': requested})
    assert response.status_code == 200
    api.db.get_candidates_by_action.assert_called_once_with(7, 'hired', 41, limit=expected)
    body = response.json()
    assert body['status'] == 'hired'
    assert body['count'] == 1
    candidate, = body['candidates']
    assert candidate['search_result_id'] == 12
    assert candidate['candidate_name'] == 'Unknown'
    assert candidate['match_score'] == 91.5
    assert candidate['actioned_at'] == when.isoformat()
    assert 'internal' not in candidate


def test_unknown_candidate_status_never_queries_database(api):
    response = api.client.get('/api/candidates-by-status?status=unknown')
    assert response.status_code == 400
    assert 'Invalid status' in response.json()['detail']
    api.db.get_candidates_by_action.assert_not_called()


def test_history_page_takes_precedence_and_count_uses_same_scope(api):
    when = datetime(2025, 1, 2, 10, tzinfo=timezone.utc)
    api.db.get_search_history.return_value = [{'search_timestamp': when, 'top_results': [1, 2, 3, 4]}]
    api.db.count_search_history.return_value = 102
    response = api.client.get('/api/search-history', params={
        'page': 2, 'page_size': 150, 'limit': 5, 'offset': 7, 'user_id': 99, 'company_id': 42})
    assert response.status_code == 200
    api.db.get_search_history.assert_called_once_with(limit=100, offset=100, user_id=7, company_id=41)
    api.db.count_search_history.assert_called_once_with(user_id=7, company_id=41)
    assert response.json() == {
        'history': [{'search_timestamp': when.isoformat(), 'top_results': [1, 2, 3]}],
        'success': True, 'total': 102, 'offset': 100, 'limit': 100, 'page': 2,
        'page_size': 100, 'has_more': True}


def test_global_history_clamps_negative_paging_and_reports_last_page(root):
    root.db.get_search_history.return_value = [{'id': 12}]
    root.db.count_search_history.return_value = 1
    response = root.client.get('/api/search-history?limit=-5&offset=-2')
    assert response.status_code == 200
    assert response.json()['has_more'] is False
    assert response.json()['page'] == 1
    root.db.get_search_history.assert_called_once_with(limit=1, offset=0)
    root.db.count_search_history.assert_called_once_with()


def test_history_count_failure_does_not_expose_partial_history_or_storage_details(api):
    api.db.get_search_history.return_value = [{'search_query': 'synthetic-query'}]
    api.db.count_search_history.side_effect = RuntimeError('storage-marker')
    response = api.client.get('/api/search-history')
    assert response.status_code == 500
    assert response.json() == {'detail': 'Search history is temporarily unavailable.'}


def test_reopened_search_scopes_results_and_filters_to_session_company(api):
    api.db.get_search_results.return_value = [{
        'id': 12, 'candidate_name': 'Sample', 'file_path': 'sample.pdf',
        'gemini_analysis': 'Synthetic review', 'internal_note': 'private-marker'}]
    context = {'search_query': 'Python', 'folder_filters': ['inbox'], 'resume_filters': {'years': 3}}
    api.db.get_search_context.return_value = context
    response = api.client.get('/api/search-results/18?company_id=42')
    assert response.status_code == 200
    api.db.get_search_results.assert_called_once_with(18, company_id=41)
    api.db.get_search_context.assert_called_once_with(18, company_id=41)
    body = response.json()
    assert body['search_id'] == 18
    assert body['total_results'] == 1
    assert {key: body[key] for key in context} == context
    result, = body['results']
    assert result['id'] == '12'
    assert result['document_name'] == 'Sample'
    assert result['file_path'] == 'sample.pdf'
    assert result['gemini_analysis'] == 'Synthetic review'
    assert 'internal_note' not in result
