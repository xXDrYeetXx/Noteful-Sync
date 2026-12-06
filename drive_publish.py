"""Publish verified rendered PDFs to a separate private Drive folder."""
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path
import drive_pull

DEST = "bridge:Noteful Converted PDFs"

def hash_file(p, algo):
    with p.open("rb") as f:
        return hashlib.file_digest(f, algo).hexdigest()

def prefetch(destination):
    import time
    from drive_pull import bridge_args
    if destination != DEST:
        raise ValueError("Invalid publication folder")
    raw = drive_pull.run_drive(bridge_args()+["lsjson",destination,"--recursive","--files-only","--hash"],
                         check=True,stdout=subprocess.PIPE,timeout=120).stdout
    return time.monotonic(), json.loads(raw)

def publish(destination, notebooks, pdf, state, manifest, stopping, initial=None):
    if destination.rstrip("/") != DEST:
        raise ValueError("Publication is restricted to the separate Noteful Converted PDFs folder")
    config = drive_pull.BRIDGE / "rclone.conf"
    if config.stat().st_mode & 0o077:
        raise RuntimeError("Bridge credential permissions must be 0600")
    args = [str(drive_pull.BRIDGE / "rclone"), "--config", str(config), "--log-level", "NOTICE",
            "--contimeout", "15s", "--timeout", "60s", "--retries", "2"]
    def call(*parts, capture=False):
        if stopping():
            raise RuntimeError("worker stopping")
        if parts[0] in ("copy","copyto") and drive_pull.BRIDGE != drive_pull.PRIMARY:
            from drive_route import verify
            verify(drive_pull.BRIDGE)
        return drive_pull.run_drive(args + list(parts), check=True, timeout=300,
                              stdout=subprocess.PIPE if capture else None)
    snapshot = json.loads((state / "drive_index.json").read_text())
    from worker import converter_fingerprint
    converter_hash = converter_fingerprint()
    records = []
    expected = {}
    for source in snapshot["files"]:
        rel = Path(source["local_path"])
        if rel.is_absolute() or ".." in rel.parts:
            raise ValueError("Unsafe notebook path")
        native = notebooks / rel
        outrel = rel.with_suffix(".pdf")
        rendered = pdf / outrel
        m = manifest.get(str(rel), {})
        item = {"notebook": source["remote_path"], "source_modified": source["modified"],
                "source_md5": source["md5"], "status": "unavailable"}
        if rendered.is_file() and m.get("pdf_sha256") == hash_file(rendered, "sha256"):
            item.update(pdf_path=str(outrel), pdf_source_sha256=m.get("source_sha256"),
                        converted_at=m.get("converted_at"), pages=m.get("pages"), pdf_sha256=m.get("pdf_sha256"))
            if native.is_file() and m.get("converter_sha256")==converter_hash and m.get("source_sha256") == hash_file(native, "sha256") and source["md5"] == hash_file(native, "md5"):
                item["status"] = m.get("conversion_status","current")
                if item["status"] == "partial":item["warnings"]=m.get("warnings",[])
            else:
                item["status"] = "previous_version"
            expected[str(outrel)] = (rendered.stat().st_size, hash_file(rendered,"md5"))
        records.append(item)
    # Explicit file list: no history, originals, or unrelated temporary files.
    with tempfile.TemporaryDirectory(prefix="noteful-publish-") as t:
        temp = Path(t)
        paths = temp / "files.txt"
        if any("\n" in name or "\r" in name for name in expected):
            raise ValueError("Unsupported newline in PDF path")
        def read_listing(snapshot=None):
            import time
            if snapshot and time.monotonic()-snapshot[0] < 2:
                listing = snapshot[1]
            else:
                listing = json.loads(call("lsjson", destination, "--recursive", "--files-only", "--hash", capture=True).stdout)
            found = {}
            for x in listing:
                name = x["Path"]
                if name not in expected and name not in ("notebook-index.json","latest-two.png","recent.json","latest_note.pdf"):
                    continue
                if name in found:
                    raise RuntimeError("Duplicate published path: "+name)
                found[name] = x
            return found
        def matches(name, size, md5):
            x = found.get(name,{})
            return x.get("Size") == size and x.get("Hashes",{}).get("md5") == md5
        # The dedicated destination already exists; verify it with one listing.
        # On unchanged cycles no copy, mkdir, or index write is necessary.
        found = read_listing(initial)
        try:
            from latest_preview import publish_preview, newest, document_identity
            preview_records = [dict(r,native_id=f["id"]) for r,f in zip(records,snapshot["files"])]
            top = newest(preview_records)
            if top is not None:
                source = next(f for f in snapshot["files"] if f["id"] == top["native_id"])
                try:
                    top["document_id"] = document_identity(notebooks / source["local_path"])
                except (OSError,ValueError,KeyError):
                    pass
            preview = publish_preview(preview_records,pdf,state,temp,destination,found,call)
        except Exception as exc:
            # Surface failures so the worker retries instead of reporting stale recent files as healthy.
            raise RuntimeError("Recent publication failed: "+str(exc)[:350]) from exc
        changed = [name for name,(size,md5) in expected.items() if not matches(name,size,md5)]
        if changed:
            paths.write_text("".join(name+"\n" for name in sorted(changed)))
            call("copy", str(pdf), destination, "--files-from-raw", str(paths),
                 "--checksum", "--transfers", "2", "--checkers", "4")
            found = read_listing()
        for name,(size,md5) in expected.items():
            if not matches(name,size,md5):
                raise RuntimeError("Published checksum mismatch: "+name)
        for item in records:
            if item.get("pdf_path") in found:
                item["pdf_drive_id"] = found[item["pdf_path"]]["ID"]
        records.sort(key=lambda r:(r["notebook"],r["source_md5"] or "",r.get("pdf_path","")))
        index = {"source_verified_at": snapshot["verified_at"],
                 "notice": "Check status before treating a PDF as current. Partial PDFs may omit unsupported content; do not grade from them. Original native backups remain intact. No public sharing. Timestamp is the source snapshot at last index content change; server status tracks later verification.",
                 "notebooks": records}
        cache = state / "published_index.json"
        try:
            old = json.loads(cache.read_text())
            if old.get("notebooks") == records and old.get("notice") == index["notice"]:
                index["source_verified_at"] = old["source_verified_at"]
        except (OSError,ValueError,KeyError):
            pass
        indexfile = temp / "notebook-index.json"
        indexfile.write_text(json.dumps(index,indent=2)+"\n")
        index_changed = not matches("notebook-index.json",indexfile.stat().st_size,hash_file(indexfile,"md5"))
        if index_changed:
            call("copyto", str(indexfile), destination+"/notebook-index.json", "--checksum")
            check = json.loads(call("lsjson", destination+"/notebook-index.json","--stat","--hash",capture=True).stdout)
            if check.get("Hashes",{}).get("md5") != hash_file(indexfile,"md5"):
                raise RuntimeError("Published index checksum mismatch")
        if not cache.exists() or cache.read_bytes() != indexfile.read_bytes():
            from worker import atomic_json
            atomic_json(cache,index)
    counts = {k:sum(r["status"]==k for r in records) for k in ("current","partial","previous_version","unavailable")}
    return {"preview":preview,"verified_pdfs":len(expected), "pdfs_uploaded":len(changed), "index_uploaded":index_changed, **counts}
