"""Sealing backups. Run: python -m pytest -q tests"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SEAL = """
import sys
from thought import vault
key = vault.new_key()
folder = sys.argv[1]
open(folder + "/plain", "wb").write(b"a note" * 1000)
vault.encrypt_file(key, folder + "/plain", folder + "/sealed")
assert vault.is_sealed(folder + "/sealed") and b"a note" not in open(folder + "/sealed", "rb").read()
assert vault.decrypt_bytes(key, folder + "/sealed") == b"a note" * 1000
try:
    vault.decrypt_bytes(vault.new_key(), folder + "/sealed")
except Exception:
    print("sealed")
"""


def test_sealing_a_file(tmp_path):
    """In its own process, because macOS kills a program that loads its built-in libcrypto."""
    done = subprocess.run([sys.executable, "-c", SEAL, str(tmp_path)], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and done.stdout.strip() == "sealed", done.stderr
