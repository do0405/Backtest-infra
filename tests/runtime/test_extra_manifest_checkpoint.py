"""The delta manifest stays small however large the durable Extra checkpoint grows."""
from contextlib import contextmanager
from datetime import date
import importlib
import inspect
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def worker(monkeypatch):
    source = os.environ.get('EXTRA_RUNTIME_SOURCE')
    if not source:
        pytest.skip('EXTRA_RUNTIME_SOURCE must point to the extracted extra runtime')
    monkeypatch.syspath_prepend(str(Path(source) / 'src'))
    module = importlib.import_module('backtest_data.remote.worker')
    assert Path(module.__file__).is_relative_to(Path(source).resolve())
    return module


@pytest.fixture
def cycle(worker, monkeypatch, tmp_path):
    from backtest_data.ingestion import quota
    session = Mock()
    session.scalar.return_value = None
    session.scalars.return_value = []
    session.get.return_value = SimpleNamespace(id='original', members=[None] * 17758,
        scope={'output_start': '2016-01-01', 'output_end': '2026-10-07'})

    @contextmanager
    def transaction(engine):
        yield session
    monkeypatch.setattr(worker, 'transaction', transaction)
    monkeypatch.setattr(worker, 'tables', lambda: {})
    monkeypatch.setattr(worker, 'validate_ownership', lambda value: [{'source': 'krx', 'domain': 'prices'}])
    monkeypatch.setattr(quota, 'snapshot_rate_state', lambda *args, **kwargs: {'version': 1})

    def run(handler_state, **kwargs):
        return worker.run_cycle(None, tmp_path / 'raw', ownership={'owner_id': 'extra-test', 'manifest_id': 'original'},
            planned_jobs=[], incoming_bundles=[], output_root=tmp_path / 'outgoing', transport_root=tmp_path / 'store',
            stream_id='extra-test', sequence=1, budget_seconds=300,
            source_handlers=lambda *args, **options: {'source_handler_state': handler_state}, **kwargs)
    return run


def manifest_of(tmp_path, result):
    from backtest_data.remote.bundle import read_manifest
    return read_manifest(tmp_path / 'store' / 'bundles' / result['head']['bundle_id'])


def test_checkpoint_larger_than_the_manifest_bound_still_publishes(worker, cycle, tmp_path):
    state = {'windows': ['x' * 1024**2] * 129, 'last': date(2026, 12, 25)}
    retained = {}
    options = {'retained_checkpoint': retained} if 'retained_checkpoint' in inspect.signature(worker.run_cycle).parameters else {}
    result = cycle(state, **options)
    path = tmp_path / 'store' / 'bundles' / result['head']['bundle_id'] / 'manifest.json'
    assert path.stat().st_size < 64 * 1024
    assert retained['source_handler_state'] == state


def test_retained_checkpoint_equals_the_state_formerly_read_from_the_manifest(cycle, tmp_path):
    from backtest_data.remote.codec import unpack
    state = {'windows': ('a', 'b'), 'last': date(2026, 12, 25)}
    retained = {}
    result = cycle(state, retained_checkpoint=retained)
    manifest = unpack(manifest_of(tmp_path, result)['checkpoint'])
    cursor = {'stream_id': 'extra-test', 'sequence': 1, 'previous_bundle_id': None}
    assert manifest == {'version': 2, 'data_export_cursor': cursor, 'coverage_complete': False}
    assert retained['source_handler_state'] == {'windows': ['a', 'b'], 'last': date(2026, 12, 25)}
    assert {**retained, **manifest} == retained


def test_callers_without_separate_storage_keep_the_complete_manifest_checkpoint(cycle, tmp_path):
    from backtest_data.remote.codec import unpack
    result = cycle({'last': date(2026, 12, 25)})
    assert unpack(manifest_of(tmp_path, result)['checkpoint'])['source_handler_state'] == {'last': date(2026, 12, 25)}


def test_separate_storage_target_must_start_empty(cycle):
    with pytest.raises(ValueError, match='empty retained checkpoint'):
        cycle({}, retained_checkpoint={'stale': True})
