"""Verify a complete set before restore or offsite promotion; no restore is performed."""
import hashlib,json
from pathlib import Path
import sys

def verify(root):
    root=Path(root)
    manifest=json.loads((root/"manifest.json").read_text(encoding="utf8"))
    if manifest.get("schema")!="solo-pr-backup/1":
        raise ValueError("Unknown backup manifest")
    for name,info in manifest["files"].items():
        if Path(name).name!=name:
            raise ValueError("Unsafe backup member")
        path=root/name
        digest=hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda:handle.read(1024*1024),b""):digest.update(block)
        if path.stat().st_size!=info["bytes"] or digest.hexdigest()!=info["sha256"]:
            raise ValueError("Backup checksum mismatch")
    return manifest

if __name__=="__main__":
    verify(sys.argv[1])
