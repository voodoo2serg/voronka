import io,tarfile,json,hashlib
import pytest
from scripts.backup_payload import write_archive
from scripts.verify_backup import verify
from cryptography.fernet import Fernet

def test_backup_archives_explicit_key_without_logging(tmp_path,capsys):
    payment=tmp_path/"payments.env";payment.write_text("fixture=data")
    key=Fernet.generate_key().decode()
    out=io.BytesIO()
    write_archive(out,{"CRM_SECRETS_FERNET_KEY":key,"CRM_PAYMENT_SECRETS_PATH":str(payment),
        "CRM_CONNECTION_SECRETS_PATH":str(tmp_path/"none")})
    assert key not in capsys.readouterr().out
    with tarfile.open(fileobj=io.BytesIO(out.getvalue()),mode="r:gz") as arc:
        assert arc.extractfile("fernet.key").read().strip()==key.encode()
        assert all(m.mode==0o600 for m in arc.getmembers())

def test_manifest_rejects_corruption(tmp_path):
    p=tmp_path/"database.dump";p.write_bytes(b"fixture")
    info={"bytes":7,"sha256":hashlib.sha256(b"fixture").hexdigest()}
    (tmp_path/"manifest.json").write_text(json.dumps({"schema":"solo-pr-backup/1","files":{"database.dump":info}}))
    verify(tmp_path);p.write_bytes(b"changed")
    with pytest.raises(ValueError):verify(tmp_path)

def test_snapshot_script_has_no_service_interruption_or_automatic_expiry():
    from pathlib import Path
    text=(Path(__file__).parents[1]/"scripts/backup.sh").read_text()
    assert "compose stop" not in text and "compose start" not in text and "-delete" not in text
    assert "flock -n" in text and "umask 077" in text and "pg_restore --file=/dev/null" in text
