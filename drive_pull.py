"""Read-only Drive mirror using file IDs, including duplicate names."""
import collections
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import tempfile

BRIDGE = Path(__file__).resolve().parent / "config" / "noteful-drive"
PRIMARY = BRIDGE
import threading
transport_failed = threading.Event()

def run_drive(*args, **kwargs):
    try:
        return subprocess.run(*args, **kwargs)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError):
        transport_failed.set()
        raise

def bridge_args():
    config = BRIDGE / "rclone.conf"
    try:
        mode = config.stat().st_mode
    except FileNotFoundError:
        transport_failed.set()
        raise
    if mode & 0o077:
        raise RuntimeError("Bridge credential permissions must be 0600")
    return [str(BRIDGE / "rclone"), "--config", str(config), "--log-level", "ERROR",
            "--contimeout", "15s", "--timeout", "60s", "--retries", "2"]

def list_entries(source):
    result = run_drive(bridge_args() + ["lsjson", source, "--recursive", "--files-only", "--hash"],
                            check=True, stdout=subprocess.PIPE, timeout=120)
    return [x for x in json.loads(result.stdout) if x["Path"].lower().endswith(".noteful")]

def fingerprint(entries):
    # Include identity and metadata; duplicate names must remain distinct.
    return sorted((x["ID"], x["Path"], x["Size"], x.get("Hashes", {}).get("md5") or "", x.get("ModTime") or "") for x in entries)

def index_fingerprint(index):
    return sorted((x["id"],x["remote_path"],x["size"],x.get("md5") or "",x.get("modified") or "") for x in index)

def pull(source, notebooks, history, archive_file, stopping, entries=None, reader=None):
    args = bridge_args()
    remote = source.split(":", 1)[0] + ":"
    if entries is None:
        entries = list_entries(source)
    ids = set()
    downloaded = skipped = 0
    errors = []
    counts = collections.Counter(x["Path"] for x in entries)
    index = []
    local_paths = set()
    # Always suffix by stable Drive ID hash, so future duplicate names cannot
    # overwrite previous files. The original name remains readable.
    def hashfile(path, algorithm):
        with path.open("rb") as f:
            return hashlib.file_digest(f, algorithm).hexdigest()
    with tempfile.TemporaryDirectory(prefix=".drive-pull-", dir=notebooks.parent) as tmp:
        staging = Path(tmp)
        pending = []
        for entry in entries:
            if stopping():
                raise RuntimeError("worker stopping")
            fid = entry["ID"]
            if not fid or fid in ids:
                raise RuntimeError("Missing or repeated Drive file ID")
            ids.add(fid)
            rel = PurePosixPath(entry["Path"])
            if rel.is_absolute() or ".." in rel.parts:
                raise ValueError("Unsafe source path")
            suffix = hashlib.sha256(fid.encode()).hexdigest()[:20]
            path = Path(*rel.parts[:-1], rel.stem + "--" + suffix + rel.suffix)
            if str(path) in local_paths:
                raise ValueError("Local path collision")
            local_paths.add(str(path))
            dest = notebooks / path
            if not dest.resolve().is_relative_to(notebooks.resolve()):
                raise ValueError("Unsafe local path")
            hashes = entry.get("Hashes", {})
            md5 = hashes.get("md5")
            index.append({"id": fid, "remote_path": entry["Path"], "local_path": str(path), "size": entry["Size"], "md5": md5, "modified": entry.get("ModTime")})
            if not md5:
                errors.append(f"{path}: no Drive MD5; refusing unverified transfer")
                continue
            if dest.is_file() and dest.stat().st_size == entry["Size"] and hashfile(dest,"md5") == md5:
                skipped += 1
                continue
            temp = staging / (suffix + ".noteful")
            pending.append((entry, path, dest, temp, md5))
        # One process for small batches of ID/path pairs; individual files are
        # verified and committed even when another member of a batch fails.
        for start in range(0, len(pending), 10):
            if stopping():
                raise RuntimeError("worker stopping")
            batch = pending[start:start+10]
            cmd = args + ["backend","copyid",remote]
            for entry, path, dest, temp, md5 in batch:
                cmd.extend([entry["ID"],str(temp)])
            direct = False
            if reader and len(batch)==1 and 0 <= entry["Size"] <= 8*1024*1024:
                from urllib.parse import quote
                try:
                    data = reader.get("files/"+quote(entry["ID"],safe=""),alt="media",
                                      limit=entry["Size"])
                    if len(data)==entry["Size"] and hashlib.md5(data).hexdigest()==md5:
                        temp.write_bytes(data)
                        direct = True
                except Exception:
                    reader.conn.close()
            try:
                if not direct:
                    run_drive(cmd,check=True,timeout=300)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
                print(f"Drive batch error: {e.__class__.__name__}",flush=True)
            for entry, path, dest, temp, md5 in batch:
                if not temp.is_file() or temp.stat().st_size != entry["Size"] or hashfile(temp,"md5") != md5:
                    errors.append(f"{path}: download absent or checksum mismatch")
                    continue
                dest.parent.mkdir(parents=True,exist_ok=True)
                if dest.exists():
                    archive_file(dest, history / path)
                with temp.open("rb") as f:
                    os.fsync(f.fileno())
                os.replace(temp,dest)
                fd = os.open(dest.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
                downloaded += 1
            print(f"Drive pull progress: {downloaded} downloaded, {skipped} unchanged, {len(entries)} source files",flush=True)
    print(f"Drive pull: {len(entries)} files, {len(counts)} unique names, {downloaded} downloaded, {skipped} unchanged",flush=True)
    if errors:
        raise RuntimeError("; ".join(errors[:10]) + f" ({len(errors)} total errors)")

    return {"remote_files": len(entries), "remote_bytes": sum(x["Size"] for x in entries), "downloaded": downloaded, "unchanged": skipped, "verified": downloaded+skipped, "index": index}
