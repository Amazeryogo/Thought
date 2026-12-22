"""AES-256-GCM for backup files, using the OpenSSL library that Python itself is built with (no extra packages).

A sealed file is:  b"THB1" | key id (8 bytes) | nonce (12) | ciphertext | tag (16)
The header is authenticated too, so a file can't be moved to a different key or nonce unnoticed.

This file doesn't import the rest of Thought, so it also works on its own to recover a backup on another machine:
    python -m thought.vault decrypt <backup folder> <output folder> --key <key>
"""
import base64
import ctypes
import ctypes.util
import hashlib
import os
import secrets
import sys

MAGIC = b"THB1"
HEAD = len(MAGIC) + 8 + 12
TAG = 16
CHUNK = 1 << 20
_SET_TAG, _GET_TAG = 0x11, 0x10

_lib = None


def _places():
    """Where to look for libcrypto, best first."""
    if sys.platform != "darwin":
        return [ctypes.util.find_library("crypto"), "libcrypto.so.3", "libcrypto.so"]
    # macOS kills any program that loads /usr/lib/libcrypto.dylib, and that's the one find_library picks.
    # Python's own ssl module is linked to a proper OpenSSL, which can be reached through it.
    try:
        import _ssl
        ours = getattr(_ssl, "__file__", None)
    except ImportError:
        ours = None
    return [ours, "/opt/homebrew/opt/openssl@3/lib/libcrypto.3.dylib", "/usr/local/opt/openssl@3/lib/libcrypto.3.dylib"]


def lib():
    global _lib
    if _lib is None:
        for name in filter(None, _places()):
            try:
                L = ctypes.CDLL(name)
                L.EVP_aes_256_gcm
                break
            except (OSError, AttributeError):
                continue
        else:
            raise RuntimeError("OpenSSL's libcrypto isn't available, so backups can't be encrypted.")
        vp, ip = ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)
        L.EVP_CIPHER_CTX_new.restype = vp
        L.EVP_CIPHER_CTX_free.argtypes = [vp]
        L.EVP_aes_256_gcm.restype = vp
        for fn in ("EVP_EncryptInit_ex", "EVP_DecryptInit_ex"):
            getattr(L, fn).argtypes = [vp, vp, vp, ctypes.c_char_p, ctypes.c_char_p]
        for fn in ("EVP_EncryptUpdate", "EVP_DecryptUpdate"):
            getattr(L, fn).argtypes = [vp, ctypes.c_char_p, ip, ctypes.c_char_p, ctypes.c_int]
        for fn in ("EVP_EncryptFinal_ex", "EVP_DecryptFinal_ex"):
            getattr(L, fn).argtypes = [vp, ctypes.c_char_p, ip]
        L.EVP_CIPHER_CTX_ctrl.argtypes = [vp, ctypes.c_int, ctypes.c_int, ctypes.c_char_p]
        _lib = L
    return _lib


def available():
    try:
        lib()
        return True
    except RuntimeError:
        return False


def key_id(key):
    return hashlib.sha256(b"thought-backup-key" + key).digest()[:8]


def parse_key(text):
    text = "".join((text or "").split())
    try:
        key = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except ValueError:
        key = b""
    if len(key) != 32:
        raise ValueError("A backup key is 43 letters, numbers, - and _.")
    return key


def show_key(key):
    return base64.urlsafe_b64encode(key).rstrip(b"=").decode()


def new_key():
    return secrets.token_bytes(32)


class _Ctx:
    def __init__(self, key, nonce, aad, decrypt):
        L = lib()
        self.L, self.decrypt = L, decrypt
        self.ctx = L.EVP_CIPHER_CTX_new()
        init = L.EVP_DecryptInit_ex if decrypt else L.EVP_EncryptInit_ex
        if not self.ctx or init(self.ctx, L.EVP_aes_256_gcm(), None, key, nonce) != 1:
            raise RuntimeError("Couldn't start the cipher.")
        self.update(aad, aad_only=True)

    def update(self, data, aad_only=False):
        if not data:
            return b""
        out = ctypes.create_string_buffer(len(data) + 32)
        n = ctypes.c_int(0)
        fn = self.L.EVP_DecryptUpdate if self.decrypt else self.L.EVP_EncryptUpdate
        if fn(self.ctx, None if aad_only else out, ctypes.byref(n), data, len(data)) != 1:
            raise RuntimeError("The cipher failed.")
        return b"" if aad_only else out.raw[:n.value]

    def finish(self, tag=None):
        out, n = ctypes.create_string_buffer(32), ctypes.c_int(0)
        try:
            if self.decrypt:
                if self.L.EVP_CIPHER_CTX_ctrl(self.ctx, _SET_TAG, TAG, tag) != 1 or \
                        self.L.EVP_DecryptFinal_ex(self.ctx, out, ctypes.byref(n)) != 1:
                    raise ValueError("This file was changed or damaged, or the key is wrong.")
                return out.raw[:n.value]
            if self.L.EVP_EncryptFinal_ex(self.ctx, out, ctypes.byref(n)) != 1:
                raise RuntimeError("The cipher failed.")
            tag = ctypes.create_string_buffer(TAG)
            self.L.EVP_CIPHER_CTX_ctrl(self.ctx, _GET_TAG, TAG, tag)
            return out.raw[:n.value], tag.raw
        finally:
            self.L.EVP_CIPHER_CTX_free(self.ctx)


def encrypt_file(key, src, dst):
    nonce = secrets.token_bytes(12)
    head = MAGIC + key_id(key) + nonce
    ctx = _Ctx(key, nonce, head, decrypt=False)
    tmp = dst + ".sealing"
    try:
        with open(src, "rb") as fi, open(tmp, "wb") as fo:
            fo.write(head)
            while chunk := fi.read(CHUNK):
                fo.write(ctx.update(chunk))
            rest, tag = ctx.finish()
            fo.write(rest + tag)
        os.replace(tmp, dst)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def is_sealed(path):
    try:
        with open(path, "rb") as f:
            return f.read(len(MAGIC)) == MAGIC
    except OSError:
        return False


def decrypt_file(key, src, dst):
    """Write the plain file next to dst and only move it into place once the tag checks out."""
    size = os.path.getsize(src)
    tmp = dst + ".opening"
    try:
        with open(src, "rb") as fi:
            head = fi.read(HEAD)
            if len(head) < HEAD or head[:4] != MAGIC:
                raise ValueError(f"{src} isn't an encrypted backup file.")
            if head[4:12] != key_id(key):
                raise ValueError("This backup was made with a different key.")
            ctx = _Ctx(key, head[12:24], head, decrypt=True)
            left = size - HEAD - TAG
            with open(tmp, "wb") as fo:
                while left > 0:
                    chunk = fi.read(min(CHUNK, left))
                    if not chunk:
                        raise ValueError(f"{src} is cut short.")
                    left -= len(chunk)
                    fo.write(ctx.update(chunk))
                fo.write(ctx.finish(fi.read(TAG)))
        os.replace(tmp, dst)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def decrypt_bytes(key, path):
    tmp = f"{path}.{os.getpid()}.peek"
    try:
        decrypt_file(key, path, tmp)
        with open(tmp, "rb") as f:
            return f.read()
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def decrypt_tree(key, src, dst):
    count = 0
    for root, _, names in os.walk(src):
        rel = os.path.relpath(root, src)
        os.makedirs(os.path.join(dst, rel), exist_ok=True)
        for n in names:
            a, b = os.path.join(root, n), os.path.join(dst, rel, n)
            if is_sealed(a):
                decrypt_file(key, a, b)
            else:
                with open(a, "rb") as fi, open(b, "wb") as fo:
                    fo.write(fi.read())
            count += 1
    return count


def main(argv):
    if len(argv) < 4 or argv[1] != "decrypt":
        print(__doc__)
        return 2
    key_text = argv[argv.index("--key") + 1] if "--key" in argv else os.environ.get("BACKUP_KEY") or input("Backup key: ")
    n = decrypt_tree(parse_key(key_text), argv[2], argv[3])
    print(f"Opened {n} files into {argv[3]}.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
