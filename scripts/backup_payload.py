"""Write an archive to stdout; never print key or vault contents to a terminal."""
import io
import os
from pathlib import Path
import sys
import tarfile

def write_archive(output, environ=None):
    env = os.environ if environ is None else environ
    members = {}
    for setting, default, name in (
        ("CRM_PAYMENT_SECRETS_PATH", "/run/voronka/payment-secrets.env", "payment-secrets.env"),
        ("CRM_CONNECTION_SECRETS_PATH", "/run/voronka/connection-secrets.env", "connection-secrets.env"),
    ):
        path = Path(env.get(setting) or default)
        if path.is_file():
            members[name] = path.read_bytes()
    explicit = (env.get("CRM_SECRETS_FERNET_KEY") or "").strip()
    path = Path(env.get("CRM_SECRETS_FERNET_KEY_PATH") or "/run/voronka/fernet.key")
    if explicit:
        members["fernet.key"] = explicit.encode("ascii") + bytes([10])
    elif path.is_file():
        members["fernet.key"] = path.read_bytes()
    elif Path(".voronka-fernet.key").is_file():
        members["fernet.key"] = Path(".voronka-fernet.key").read_bytes()
    else:
        raise RuntimeError("Backup needs the existing Fernet key; no key was generated")
    from cryptography.fernet import Fernet
    Fernet(members["fernet.key"].strip())
    with tarfile.open(fileobj=output, mode="w|gz") as archive:
        for name, data in sorted(members.items()):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o600
            archive.addfile(info, io.BytesIO(data))

if __name__ == "__main__":
    write_archive(sys.stdout.buffer)
