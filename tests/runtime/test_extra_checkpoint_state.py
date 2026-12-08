"""Lossless Extra checkpoint publication with and without encrypted parts."""
from datetime import date
from decimal import Decimal
import importlib
import os
from pathlib import Path

import pytest


@pytest.fixture
def checkpoint(monkeypatch):
    source = os.environ.get('EXTRA_RUNTIME_SOURCE')
    if not source:
        pytest.skip('EXTRA_RUNTIME_SOURCE must point to the extracted extra runtime')
    monkeypatch.syspath_prepend(str(Path(source) / 'src'))
    monkeypatch.syspath_prepend(str(Path(source) / 'scripts'))
    return importlib.import_module('extra_checkpoint_state')


def test_oversized_state_round_trips_exactly(checkpoint, tmp_path, monkeypatch):
    state = {'source_handler_state': {'progress': '한글' * 100}, 'raw_identity_archive': {'count': 12},
             'typed': [date(2026, 12, 8), Decimal('1.2300')]}
    monkeypatch.setattr(checkpoint, 'INLINE_LIMIT', 64)
    monkeypatch.setattr(checkpoint, 'PART_LIMIT', 128)
    path = tmp_path / 'state.json.gz'
    key, binding = bytes(32), 'extra-forward-v1:1614'
    parts = checkpoint.write_checkpoint(path, state, key=key, binding=binding)
    assert len(parts) > 1
    by_name = {p.name:p for p in parts}
    fetch = lambda name, size: by_name[name]
    assert checkpoint.read_checkpoint(path, key=key, binding=binding, fetch=fetch)==state
    with pytest.raises(ValueError):
        checkpoint.read_checkpoint(path, key=key, binding='extra-forward-v1:1615', fetch=fetch)
    first = parts[0]
    content = first.read_bytes()
    first.write_bytes(content[:-1]+bytes([content[-1]^1]))
    with pytest.raises(ValueError):
        checkpoint.read_checkpoint(path, key=key, binding=binding, fetch=fetch)


def test_legacy_state_needs_no_part_fetch(checkpoint, tmp_path):
    path = tmp_path / 'state.json.gz'
    state = {'source_handler_state': {'last': date(2026, 12, 8)}}
    assert checkpoint.write_checkpoint(path, state, key=bytes(32), binding='extra-forward-v1:1')==[]
    assert checkpoint.read_checkpoint(path, key=bytes(32), binding='extra-forward-v1:1', fetch=None)==state
