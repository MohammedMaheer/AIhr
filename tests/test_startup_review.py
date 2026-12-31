"""Exercise application lifecycle without network calls or real workers."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

import database
import main
from services import deepseek_provider, managed_desktop, search_preparation_cache, task_queue
from services.email_service import DEFAULT_TEMPLATES
from vps_local import discovery_shim


@pytest.mark.parametrize("scenario", ["normal", "degraded", "disabled"])
def test_local_worker_lifecycle(monkeypatch, scenario):
    enabled = scenario != "disabled"
    monkeypatch.setenv("SMARTHR_LOCAL_MODE", "1")
    monkeypatch.setenv("TASK_MAX_ACTIVE", "2")
    monkeypatch.setattr(main, "ensure_bucket_folder_exists", Mock(return_value=True))
    db = Mock()
    db.list_email_templates.return_value = DEFAULT_TEMPLATES[:1]
    monkeypatch.setattr(database, "get_db_manager", lambda: db)
    schema, warm = Mock(), Mock()
    monkeypatch.setattr(discovery_shim, "initialize_search_schema", schema)
    monkeypatch.setattr(discovery_shim, "warm_search_runtime", warm)
    monkeypatch.setattr(task_queue, "local_queue_enabled", lambda: enabled)
    monkeypatch.setattr(main, "using_deepseek", lambda: True)
    client = Mock()
    monkeypatch.setattr(deepseek_provider, "get_client", client)
    cache = Mock()
    monkeypatch.setattr(search_preparation_cache, "DurablePreparationCache", cache)
    monkeypatch.setattr(main, "_durable_jd_preparation", None, raising=False)
    monkeypatch.setattr(managed_desktop, "compatible_model", lambda: False)
    pool = Mock()
    pool.installed.return_value = enabled
    monkeypatch.setattr(managed_desktop, "DesktopPool", pool)
    worker, scheduler = Mock(), Mock()
    for attr, factory in [("search_worker", worker), ("managed_desktop_scheduler", scheduler)]:
        monkeypatch.setattr(main.app.state, attr, None, raising=False)
        factory.return_value.stop = AsyncMock()
    monkeypatch.setattr(task_queue, "SearchWorker", worker)
    monkeypatch.setattr(managed_desktop, "DesktopScheduler", scheduler)
    if scenario == "degraded":
        for operation in (warm, cache.return_value.ensure_schema, client, pool.installed,
                          db.ensure_perf_indexes, db.cleanup_stale_data):
            operation.side_effect = RuntimeError("fixture unavailable")

    async def exercise():
        await main.startup_event()
        await main.stop_search_worker()

    asyncio.run(exercise())
    schema.assert_called_once_with()
    warm.assert_called_once_with()
    db.ensure_task_queue_schema.assert_called_once_with()
    db.ensure_candidate_state_schema.assert_called_once_with()
    seeded = [(c.kwargs["kind"], c.kwargs["name"]) for c in db.upsert_email_template.call_args_list]
    assert seeded == [(t["kind"], t["name"]) for t in DEFAULT_TEMPLATES[1:]]
    assert client.call_count == int(enabled)
    client.return_value.chat.completions.create.assert_not_called()
    assert worker.return_value.start.call_count == int(enabled)
    assert worker.return_value.stop.await_count == int(enabled)
    if enabled:
        assert worker.call_args.kwargs["max_active"] == 2
    if scenario == "normal":
        assert main._durable_jd_preparation is cache.return_value
        pool.assert_called_once_with(db, frozenset())
        scheduler.return_value.start.assert_called_once_with()
        scheduler.return_value.stop.assert_awaited_once_with()
    else:
        assert main._durable_jd_preparation is None
        scheduler.assert_not_called()
