"""Deliver authenticated data deltas to a single reviewed Price Lab recipient."""
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import struct
import time
from urllib.request import urlopen

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

RECIPIENT = bytes.fromhex("53eeedcf61818dc285a42bd1c5cbf6d22c71675e906ab41c4cc674a995ddf522")
BASE = "https://github.com/do0405/Backtest-infra/releases/download/"
STREAM = "extra-forward-v1"
BOOTSTRAP = "d636077b5439f3b66603969f331315770198a650e957fcc6d980ad6e33096f5c"
HEADER = struct.Struct(">8s12sQ")


def fetch(url, limit, digest):
    for attempt in range(4):
        try:
            with urlopen(url, timeout=120) as response:
                data = response.read(limit + 1)
            if len(data) > limit or sha256(data).hexdigest() != digest:
                raise ValueError("release digest mismatch")
            return data
        except OSError:
            if attempt == 3:
                raise RuntimeError("release unavailable") from None
            time.sleep(3 * (attempt + 1))


def seal(data, digest, tag):
    private = X25519PrivateKey.generate()
    shared = private.exchange(X25519PublicKey.from_public_bytes(RECIPIENT))
    key = HKDF(hashes.SHA256(), 32, bytes.fromhex(digest), b"price-lab-extra-v1").derive(shared)
    public = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    nonce = os.urandom(12)
    header = b"PLX01" + public + nonce
    return header + AESGCM(key).encrypt(nonce, data, header + tag.encode("ascii"))


def deliver(spec, key, folder):
    match = re.fullmatch(r"(data-extra-forward-v1-(\d{9})-r\d+-a\d+):([a-f0-9]{64})", spec)
    if not match or len(key) != 32:
        raise ValueError("invalid delivery parameters")
    tag, end, digest = match.groups()
    source = BASE + tag + "/"
    commit = json.loads(fetch(source + "commit.json", 8192, digest))
    record = commit["files"]["delta.zip.enc"]
    start = commit["start_sequence"]
    if (commit["format"] != "backtest_encrypted_commit_v1" or commit["stream_id"] != STREAM
            or commit["bootstrap_sha256"] != BOOTSTRAP or not 1 <= start <= commit["end_sequence"] == int(end)
            or not 44 < record["bytes"] <= 512 * 1024**2 + 44):
        raise ValueError("invalid data commit")
    data = fetch(source + "delta.zip.enc", record["bytes"], record["sha256"])
    magic, nonce, size = HEADER.unpack_from(data)
    if magic != b"BTENC01\0" or len(data) != size + 44 or len(data) != record["bytes"]:
        raise ValueError("invalid source envelope")
    aad = f"{STREAM}:{start}:delta.zip".encode() + b"\0" + data[:HEADER.size]
    clear = AESGCM(key).decrypt(nonce, data[HEADER.size:], aad)
    with (folder / (tag + ".plx")).open("xb") as output:
        output.write(seal(clear, digest, tag))


if __name__ == "__main__":
    specs = os.environ["BATCH"].split(",")
    if not 1 <= len(specs) <= 32:
        raise ValueError("invalid batch size")
    key = base64.b64decode(os.environ.pop("REMOTE_EXTENDED_DELIVERY_KEY"), validate=True)
    folder = Path("delivery")
    folder.mkdir(mode=0o700)
    for spec in specs:
        deliver(spec, key, folder)
