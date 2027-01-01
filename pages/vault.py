"""パスワードによる暗号化 (PBKDF2-SHA256 + AES-256-GCM)。static側の pages.js と同じ形式。"""
import base64
import gzip
import json
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

ITERATIONS = 600_000


def _key(password, salt):
    return PBKDF2HMAC(SHA256(), 32, salt, ITERATIONS).derive(password.encode())


def seal(password, value):
    salt, iv = os.urandom(16), os.urandom(12)
    data = gzip.compress(json.dumps(value, ensure_ascii=False).encode())
    return salt + iv + AESGCM(_key(password, salt)).encrypt(iv, data, None)


def unseal(password, blob):
    return json.loads(gzip.decompress(AESGCM(_key(password, blob[:16])).decrypt(blob[16:28], blob[28:], None)))


def unseal_text(password, text):
    text = text.strip()
    return unseal(password, base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
