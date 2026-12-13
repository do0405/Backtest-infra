"""Offline tests for the fixed-recipient Extra transport."""
import hashlib
import json
import os

import pytest
from cryptography.exceptions import InvalidTag

from scripts import extra_delivery as delivery


def test_delivery(tmp_path, monkeypatch):
    tag = "data-extra-forward-v1-000000001-r123-a1"
    key = os.urandom(32)
    nonce = os.urandom(12)
    body = b"fixture"
    header = delivery.HEADER.pack(b"BTENC01\0", nonce, len(body))
    aad = b"extra-forward-v1:1:delta.zip\0" + header
    delta = header + delivery.AESGCM(key).encrypt(nonce, body, aad)
    record = {"bytes": len(delta), "sha256": hashlib.sha256(delta).hexdigest()}
    commit = json.dumps({"format": "backtest_encrypted_commit_v1", "stream_id": delivery.STREAM,
                         "bootstrap_sha256": delivery.BOOTSTRAP, "start_sequence": 1,
                         "end_sequence": 1, "files": {"delta.zip.enc": record}}).encode()
    digest = hashlib.sha256(commit).hexdigest()
    spec = tag + ":" + digest
    root = delivery.BASE + tag + "/"
    files = {root + "commit.json": commit, root + "delta.zip.enc": delta}
    import io
    monkeypatch.setattr(delivery, "urlopen", lambda url, timeout: io.BytesIO(files[url]))
    with pytest.raises(ValueError):
        delivery.deliver("../" + spec, key, tmp_path)
    with pytest.raises(InvalidTag):
        delivery.deliver(spec, os.urandom(32), tmp_path)
    with pytest.raises(ValueError):
        delivery.deliver(tag + ":" + "0" * 64, key, tmp_path)
    assert not list(tmp_path.iterdir())
    receiver = delivery.X25519PrivateKey.generate()
    monkeypatch.setattr(delivery, "RECIPIENT", receiver.public_key().public_bytes(
        delivery.serialization.Encoding.Raw, delivery.serialization.PublicFormat.Raw))
    delivery.deliver(spec, key, tmp_path)
    result = (tmp_path / (tag + ".plx")).read_bytes()
    secret = receiver.exchange(delivery.X25519PublicKey.from_public_bytes(result[5:37]))
    derived = delivery.HKDF(delivery.hashes.SHA256(), 32, bytes.fromhex(digest),
                            b"price-lab-extra-v1").derive(secret)
    assert delivery.AESGCM(derived).decrypt(result[37:49], result[49:], result[:49] + tag.encode()) == body
