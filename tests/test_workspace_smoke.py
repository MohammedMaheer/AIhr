"""HTTP regression checks in an isolated PostgreSQL workspace."""
from unittest.mock import Mock

import main
import pytest
from test_folder_tag_e2e import flow, queue_db, seed  # noqa: F401


def test_history_reads_and_removals_use_the_same_scope(flow):
    with flow.db.get_cursor() as (cur, _):
        cur.execute("""INSERT INTO search_history(created_by_user_id,company_id,search_query)
            VALUES (7,1,'one'),(7,2,'other workspace'),(8,1,'peer'),(7,1,'two')""")
    client = flow.client
    page = client.get('/api/search-history?page=1&page_size=1').json()
    assert page['total'] == 2 and page['has_more'] and len(page['history']) == 1
    assert client.delete('/api/search-history/2').status_code == 404
    assert client.delete('/api/search-history/3').status_code == 404
    assert client.delete('/api/search-history/1').status_code == 200
    assert client.delete('/api/search-history').json() == {'success': True, 'deleted': 1}
    assert client.get('/api/search-history').json()['total'] == 0
    assert flow.db.count_search_history() == 2


@pytest.mark.parametrize('path', ['/api/search-history', '/api/search-history/1'])
def test_history_removal_requires_active_company(flow, path):
    flow.actor['user'] = {'id': 7, 'user_type': 'tenant_user'}
    assert flow.client.delete(path).status_code == 403


def test_private_library_index_and_preview(flow, monkeypatch):
    seed(flow)
    client = flow.client
    monkeypatch.setattr(main, 'CREDENTIALS_PATH', 'not-installed.json')
    monkeypatch.delenv('K_SERVICE', raising=False)
    status = client.get('/api/vector-status').json()
    assert status['configured'] and status['backend'] == 'pgvector'
    assert not status['credentials_found'] and not status['credentials_path']
    folders = client.get('/api/resume-folders').json()
    assert folders['supported'] and folders['folders'] and folders['tag_counts']['UI design']
    library = client.get('/api/resume-library?query=child&limit=999&offset=-2').json()
    assert library['total'] == 1 and library['limit'] == 100 and library['offset'] == 0
    path = '/api/resume-library/' + str(library['uploads'][0]['id'])
    record = client.get(path).json()
    assert 'WordPress' in record['text'] and 'Web design' in record['tags']
    flow.actor['user'] = flow.db.get_hr_task_user(8, 2)
    assert client.get(path).status_code == 404
    assert client.post('/api/smart-search').status_code == 410


def test_workspace_templates_and_defaults(flow, monkeypatch):
    templates = Mock(side_effect=lambda company, kind: [{'id': 1}] if company else [{'id': 1}, {'id': 2}])
    save = Mock(return_value=8)
    monkeypatch.setattr(flow.db, 'list_email_templates', templates)
    monkeypatch.setattr(flow.db, 'upsert_email_template', save)
    client = flow.client
    assert client.get('/api/email-templates?kind=custom').json()['templates'] == [{'id': 1}, {'id': 2}]
    assert client.post('/api/email-templates', json={}).status_code == 422
    data = dict(name='Example', kind='custom', subject='Update', body='Thank you for applying.')
    assert client.post('/api/email-templates', json=data).json()['template_id'] == 8
    assert save.call_args.kwargs['company_id'] == 1 and save.call_args.kwargs['created_by'] == 7


def test_admin_stats_and_usage(flow, monkeypatch):
    monkeypatch.setitem(main.app.dependency_overrides, main.require_super_admin, lambda: flow.actor['user'])
    monkeypatch.setitem(main.app.dependency_overrides, main.require_tenant_admin, lambda: flow.actor['user'])
    db = flow.db
    monkeypatch.setattr(db, 'get_system_stats', lambda: {'users': 12})
    monkeypatch.setattr(db, 'get_all_companies', lambda: [{'id': 1}])
    stats = dict(total_resumes=20, max_resumes=50, total_searches=75, max_searches=50)
    monkeypatch.setattr(db, 'get_company_stats', lambda company: stats if company == 1 else {})
    client = flow.client
    assert client.get('/api/system-stats').json()['stats']['users'] == 12
    assert client.get('/api/companies').json()['companies'] == [{'id': 1}]
    assert client.get('/api/company-stats').json()['stats'] == stats
    usage = client.get('/api/company-resource-usage').json()['resource_usage']
    assert usage['resumes']['usage_percent'] == 40 and usage['searches']['usage_percent'] == 100
