"""Drive-specific regression tests, without cloud writes."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import subprocess
import drive_pull
from worker import archive_file

with TemporaryDirectory(prefix="noteful-drive-test-") as t:
    root = Path(t)
    bridge=root/"bridge"; bridge.mkdir()
    cfg=bridge/"rclone.conf"; cfg.touch(); cfg.chmod(0o600)
    notes=root/"notes"; notes.mkdir()
    live={"id-a":b"first", "id-b":b"second"}
    listed=dict(live)
    calls=[]
    fail_listing=False
    def simulate(cmd, **kwargs):
        if "lsjson" in cmd:
            if fail_listing:
                raise subprocess.CalledProcessError(1,cmd)
            entries=[dict(Path="Synthetic/Example.noteful", ID=k, Size=len(v),
                          Hashes={"md5":hashlib.md5(v).hexdigest()}) for k,v in listed.items()]
            return subprocess.CompletedProcess(cmd,0,stdout=json.dumps(entries).encode())
        pos=cmd.index("copyid")+2
        pairs=list(zip(cmd[pos::2],cmd[pos+1::2]))
        calls.extend(k for k,p in pairs)
        for k,p in pairs:
            Path(p).write_bytes(live[k])
        return subprocess.CompletedProcess(cmd,0)
    def pull(cycle):
        return drive_pull.pull("bridge:Noteful Backup",notes,root/"history"/cycle,archive_file,lambda:False)
    with patch.object(drive_pull,"BRIDGE",bridge), patch.object(drive_pull.subprocess,"run",side_effect=simulate):
        a=pull("one")
        assert a["verified"]==2 and a["downloaded"]==2
        assert len(list(notes.rglob("*.noteful")))==2
        paths={r["id"]:notes/r["local_path"] for r in a["index"]}
        assert paths["id-a"].read_bytes()==b"first"
        assert paths["id-b"].read_bytes()==b"second"
        calls.clear()
        a=pull("two")
        assert a["unchanged"]==2 and a["downloaded"]==0 and not calls
        live["id-a"]=listed["id-a"]=b"new first"
        a=pull("three")
        assert a["downloaded"]==1 and calls==["id-a"]
        assert paths["id-a"].read_bytes()==b"new first"
        assert (root/"history/three"/paths["id-a"].relative_to(notes)).read_bytes()==b"first"
        listed.pop("id-b"); live.pop("id-b")
        a=pull("four")
        assert a["remote_files"]==1 and paths["id-b"].read_bytes()==b"second"
        listed["id-a"]=b"expected latest"
        live["id-a"]=b"bad download"
        try:
            pull("five")
            raise AssertionError("checksum mismatch accepted")
        except RuntimeError as e:
            assert "checksum mismatch" in str(e)
        assert paths["id-a"].read_bytes()==b"new first"
        fail_listing=True
        try:
            pull("six")
            raise AssertionError("listing failure accepted")
        except subprocess.CalledProcessError:
            pass
        assert paths["id-a"].read_bytes()==b"new first"
        assert paths["id-b"].read_bytes()==b"second"
        fail_listing=False
        live["id-a"]=listed["id-a"]
        a=pull("seven")
        assert a["downloaded"]==1 and paths["id-a"].read_bytes()==b"expected latest"
        paths["id-a"].write_bytes(b"local corruption")
        a=pull("eight")
        assert a["downloaded"]==1 and paths["id-a"].read_bytes()==b"expected latest"
print("PASS: duplicates, unchanged skip, changed file history, remote deletion retention, corrupt download rejection, listing outage preservation, retry and local corruption repair")
