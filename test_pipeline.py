#!/usr/bin/env python3
"""Synthetic Noteful fixture and isolated local rclone end-to-end integration test."""
from pathlib import Path
import json, os, struct, subprocess, sys, tempfile, time
import fitz

APP = Path(__file__).resolve().parent
from synthetic_fixture import fixture

with tempfile.TemporaryDirectory(prefix="noteful-test-") as tmp:
    base=Path(tmp); root=base/"worker"; root.mkdir()
    source=base/"source"; source.mkdir()
    destination=base/"destination"; destination.mkdir()
    cfg=root/"config"; cfg.mkdir()
    (cfg/"settings.json").write_text(json.dumps({"interval_seconds":300,"source":"source:"+str(source),"nextcloud_destination":"destination:"+str(destination)}))
    (cfg/"rclone.conf").write_text("[source]\ntype = local\n[destination]\ntype = local\n")
    (cfg/"rclone.conf").chmod(0o600)
    fixture(source/"test.noteful",50)
    env=dict(os.environ,NOTEFUL_BACKUP_ROOT=str(root))
    cmd=[sys.executable,str(APP/"worker.py")]
    proc=subprocess.Popen(cmd+["run"],env=env)
    try:
        def trigger(expected):
            subprocess.run(cmd+["sync-now","--wait","45"],env=env,check=True)
            status=json.loads((root/"state/status.json").read_text())
            assert status["source"]==status["nextcloud"]=="ok",status
            assert status["converted"]==expected,status
        # Startup runs automatically. Wait for it before triggering.
        for _ in range(45):
            status_path=root/"state/status.json"
            if status_path.exists():
                status=json.loads(status_path.read_text())
                if status.get("completed_at"): break
            time.sleep(1)
        else: raise RuntimeError("startup cycle never completed")
        assert status["converted"]==1 and status["source"]==status["nextcloud"]=="ok",status
        assert (destination/"notebooks/test.noteful").exists()
        out=destination/"pdf/test.pdf"
        with fitz.open(out) as pdf:
            assert len(pdf)==1 and len(pdf[0].get_drawings())==1
        trigger(0)
        time.sleep(1.2)
        fixture(source/"test.noteful",80)
        trigger(1)
        assert list((root/"history").rglob("*.noteful"))
        assert list((root/"history").rglob("*.pdf"))
        with fitz.open(out) as pdf:
            assert abs(pdf[0].get_drawings()[0]["rect"].x1-80)<0.01
        # Corruption must not overwrite the last good PDF.
        before=out.read_bytes()
        time.sleep(1.2)
        (source/"test.noteful").write_bytes(b"invalid")
        bad=subprocess.run(cmd+["sync-now","--wait","45"],env=env)
        assert bad.returncode==0,bad.returncode
        status=json.loads((root/"state/status.json").read_text())
        assert status["source"]=="ok" and status["conversion_error_count"]==1 and status["state"]=="degraded"
        assert out.read_bytes()==before
        print("PASS: startup, manual trigger, local rclone pull/publish, incremental conversion, version history, invalid-source protection")
    finally:
        proc.terminate()
        proc.wait(timeout=15)
