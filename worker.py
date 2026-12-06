#!/usr/bin/env python3
"""Persistent Noteful mirror, converter and on-demand trigger. One worker at a time."""
import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(os.environ.get("NOTEFUL_BACKUP_ROOT", Path(__file__).resolve().parent)).resolve()
STATE = ROOT / "state"
CONFIG = ROOT / "config/settings.json"
RCLONE_CONFIG = ROOT / "config/rclone.conf"
NOTEBOOKS = ROOT / "notebooks"
PDF = ROOT / "pdf"
HISTORY = ROOT / "history"
RCLONE = Path(__file__).resolve().parent / "bin/rclone"
CONVERTER = Path(__file__).resolve().parent / "noteful_to_pdf.py"
stopping = False

def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")

def atomic_json(path, obj):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(obj, f, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)

def read_json(path, default):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default

def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()

def log(msg):
    print(f"{now()} {msg}", flush=True)

def config():
    c = read_json(CONFIG, {})
    interval = c.get("interval_seconds", 300)
    if isinstance(interval, bool) or not isinstance(interval, int) or interval < 3:
        raise ValueError("interval_seconds must be an integer >= 3")
    audit = c.get("full_audit_seconds", 300)
    if isinstance(audit,bool) or not isinstance(audit,int) or audit < interval:
        raise ValueError("full_audit_seconds must be an integer >= interval_seconds")
    for key in ("source", "nextcloud_destination"):
        val = c.get(key, "")
        if not isinstance(val, str) or (val and ":" not in val):
            raise ValueError(f"{key} must be an rclone remote:path or empty")
    if c.get("nextcloud_destination") and c.get("source"):
        if c["source"].split(":")[0] == c["nextcloud_destination"].split(":")[0]:
            raise ValueError("Use separate rclone remotes for source and destination")
    return c, interval

def rclone(*args):
    if not RCLONE_CONFIG.is_file():
        raise RuntimeError("rclone credentials not configured")
    if RCLONE_CONFIG.stat().st_mode & 0o077:
        raise RuntimeError("rclone.conf permissions must be 0600")
    if stopping:
        raise RuntimeError("worker is stopping")
    subprocess.run([str(RCLONE), "--config", str(RCLONE_CONFIG), "--log-level", "NOTICE",
                    "--contimeout", "15s", "--timeout", "60s", "--retries", "2",
                    *map(str, args)], check=True, timeout=1800)

def archive_file(src, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".archive-")
        os.close(fd)
        try:
            shutil.copy2(src, tmp)
            with open(tmp, "rb") as f:
                os.fsync(f.fileno())
            os.replace(tmp, dest)
        finally:
            Path(tmp).unlink(missing_ok=True)

def converter_fingerprint():
    """Hash every source module used by the converter, including vendor parsers."""
    paths=[CONVERTER,CONVERTER.parent/"strict_decoder.py",CONVERTER.parent/"ink_render.py",CONVERTER.parent/"partial_decoder.py"]
    paths += sorted((CONVERTER.parent/"noteful_reader").glob("*.py"))
    h=hashlib.sha256()
    for path in paths:
        h.update(path.name.encode()+b"\0"+path.read_bytes()+b"\0")
    return h.hexdigest()

def convert_all(manifest, cycle_id, active=None):
    converted = skipped = 0
    errors = []
    converter_hash = converter_fingerprint()
    compatible = {converter_hash}
    failures = read_json(STATE / "conversion_failures.json", {})
    # Drive IDs change on edits; historical files are retained but not routinely rendered.
    candidates = (sorted(NOTEBOOKS.rglob("*")) if active is None else
                  [NOTEBOOKS / x["local_path"] for x in sorted(active,
                       key=lambda x: x.get("modified") or "", reverse=True)])
    started = time.monotonic()
    child_env = dict(os.environ, OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1",
                     MKL_NUM_THREADS="1", NUMEXPR_NUM_THREADS="1", BLIS_NUM_THREADS="1")
    for src in candidates:
        if stopping:
            raise RuntimeError("worker is stopping")
        if not src.is_file() or src.is_symlink() or src.suffix.lower() != ".noteful":
            continue
        rel = src.relative_to(NOTEBOOKS)
        key = str(rel)
        out = PDF / rel.with_suffix(".pdf")
        tmp = None
        sha = None
        try:
            sha = digest(src)
            previous = manifest.get(key, {})
            failed = failures.get(key, {})
            if failed.get("source_sha256") == sha and failed.get("converter_sha256") in compatible and not (failed.get("converter_sha256") != converter_hash and "Expected one embedded PDF" in failed.get("reason","")) and (not failed.get("retry_at") or time.time() < failed["retry_at"]):
                errors.append(f"{key}: {failed['reason']} (cached; retry on source/converter change)")
                continue
            if previous.get("source_sha256") == sha and previous.get("converter_sha256") in compatible and out.is_file() and digest(out) == previous.get("pdf_sha256"):
                skipped += 1
                continue
            if time.monotonic() - started >= 40:
                errors.append(f"{key}: deferred to next full cycle (conversion time budget)")
                continue
            out.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=out.parent, prefix=".convert-", suffix=".pdf")
            os.close(fd)
            # Validate within the child so large PDF rendering allocations are released.
            validation = ("import sys,json,fitz; from noteful_to_pdf import best_effort; "
                          "result=best_effort(sys.argv[1],sys.argv[2]); "
                          "d=fitz.open(sys.argv[2]); "
                          "assert d.is_pdf and not d.is_encrypted and len(d)>0; "
                          "[None for p in d if p.get_pixmap(matrix=fitz.Matrix(.25,.25),alpha=False) is None]; "
                          "print(json.dumps({'validated_pages':len(d),'status':result['status'],'warnings':result['warnings']})); d.close()")
            log(f"Converting {key}")
            proc = subprocess.run([sys.executable, "-c", validation, str(src), tmp],
                                  cwd=CONVERTER.parent, env=child_env,
                                  capture_output=True, text=True, timeout=30)
            if proc.returncode or "Warning: unsupported" in proc.stdout or "Warning: unsupported" in proc.stderr:
                reason = (proc.stdout + proc.stderr).strip().splitlines()
                reason = reason[-1] if reason else "converter failed"
                failures[key] = {"source_sha256": sha, "converter_sha256": converter_hash, "reason": reason, "failed_at": now()}
                if proc.returncode < 0:
                    failures[key]["retry_at"] = time.time() + 90
                atomic_json(STATE / "conversion_failures.json", failures)
                raise RuntimeError(reason)
            if digest(src) != sha:
                raise RuntimeError("source changed during conversion; retry next cycle")
            result = json.loads(proc.stdout.strip().splitlines()[-1])
            pages = result["validated_pages"]
            require_status = result.get("status")
            if require_status not in ("current","partial") or bool(result.get("warnings")) != (require_status=="partial"):
                raise ValueError("Invalid converter warning status")
            if not isinstance(pages,int) or pages < 1:
                raise ValueError("invalid generated PDF")
            pdf_hash = digest(Path(tmp))
            if out.exists() and digest(out) != pdf_hash:
                archive_file(out, HISTORY / cycle_id / "pdf" / rel.with_suffix(".pdf"))
            os.replace(tmp, out)
            tmp = None
            manifest[key] = {"source_sha256": sha, "converter_sha256": converter_hash,
                             "pdf_sha256": pdf_hash, "pages": pages, "converted_at": now(),
                             "conversion_status": require_status, "warnings": result["warnings"]}
            atomic_json(STATE / "manifest.json", manifest)
            if key in failures:
                del failures[key]
                atomic_json(STATE / "conversion_failures.json", failures)
            converted += 1
            log(f"Converted {key}: {pages} pages")
        except subprocess.TimeoutExpired:
            reason = "conversion exceeded 30-second time budget; retry after cooldown"
            if sha is not None:
                failures[key] = {"source_sha256":sha,"converter_sha256":converter_hash,
                                 "reason":reason,"failed_at":now(),"retry_at":time.time()+90}
                atomic_json(STATE / "conversion_failures.json", failures)
            errors.append(f"{key}: {reason}")
            log(f"Conversion deferred; keeping previous PDF: {key}: {reason}")
        except Exception as e:
            errors.append(f"{key}: {e}")
            log(f"Conversion failed; keeping previous PDF: {key}: {e}")
        finally:
            if tmp:
                Path(tmp).unlink(missing_ok=True)
    return converted, skipped, errors

def cycle(request, previous, interval, entries=None, reader=None):
    cycle_id = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8]
    status = {"state": "running", "started_at": now(), "cycle_id": cycle_id,
              "request": request, "last_completed_request": previous.get("last_completed_request"),
              "last_success": previous.get("last_success"), "last_source_success": previous.get("last_source_success"), "last_drive_publish_success": previous.get("last_drive_publish_success"), "interval_seconds": interval}
    atomic_json(STATE / "status.json", status)
    errors = []
    converted = skipped = 0
    source_state = destination_state = "disabled"
    conversion_errors = []
    sync_metrics = {}
    drive_state = "disabled"
    drive_metrics = {}
    try:
        c, interval = config()
        started = time.monotonic()
        if c.get("source"):
            try:
                if c["source"].startswith("bridge:"):
                    from drive_pull import pull
                    sync_metrics = pull(c["source"], NOTEBOOKS, HISTORY / cycle_id / "notebooks", archive_file, lambda: stopping, entries=entries, reader=reader)
                    index = sync_metrics.pop("index")
                    atomic_json(STATE / "drive_index.json", {"verified_at": now(), "source": c["source"], "files": index})
                else:
                    rclone("copy", c["source"], NOTEBOOKS, "--include", "*.[nN][oO][tT][eE][fF][uU][lL]",
                           "--backup-dir", HISTORY / cycle_id / "notebooks")
                source_state = "ok"
                status["last_source_success"] = now()
                status.update(source=source_state, sync=sync_metrics)
                atomic_json(STATE / "status.json", status)
            except Exception as e:
                source_state = "error"
                errors.append(f"source pull: {e}")
        pulled = time.monotonic()
        status["phase"] = "conversion"
        atomic_json(STATE / "status.json", status)
        initial = None
        manifest = read_json(STATE / "manifest.json", {})
        if c.get("source","").startswith("bridge:"):
            if source_state == "ok":
                active = read_json(STATE / "drive_index.json", {})["files"]
                from drive_publish import DEST, prefetch
                if sync_metrics.get("downloaded") and c.get("drive_pdf_destination")==DEST:
                    from concurrent.futures import ThreadPoolExecutor
                    with ThreadPoolExecutor(1) as pool:
                        future = pool.submit(prefetch, DEST)
                        converted, skipped, conversion_errors = convert_all(manifest, cycle_id, active=active)
                        try:
                            initial = future.result()
                        except Exception:
                            log("Destination prefetch failed, retrying during publication")
                else:
                    converted, skipped, conversion_errors = convert_all(manifest, cycle_id, active=active)
            else:
                conversion_errors = ["Conversion postponed until source snapshot is verified"]
        else:
            converted, skipped, conversion_errors = convert_all(manifest, cycle_id)
        rendered = time.monotonic()
        status.update(phase="publication",converted=converted,unchanged=skipped,
                      conversion_error_count=len(conversion_errors))
        atomic_json(STATE / "status.json", status)
        # Conversion failures are separate from backup failures.
        if c.get("drive_pdf_destination"):
            drive_state = "waiting_for_source"
            if source_state == "ok":
                try:
                    from drive_publish import publish
                    drive_metrics = publish(c["drive_pdf_destination"], NOTEBOOKS, PDF, STATE, manifest, lambda: stopping, initial=initial)
                    drive_state = "ok"
                    status["last_drive_publish_success"] = now()
                except Exception as e:
                    drive_state = "error"
                    errors.append(f"Drive PDF publish: {e}")
        status["stage_seconds"] = dict(pull=round(pulled-started,3),
            conversion=round(rendered-pulled,3),publish=round(time.monotonic()-rendered,3))
        if c.get("nextcloud_destination"):
            try:
                # No deletion propagation. Keep versioned history locally.
                dest = c["nextcloud_destination"].rstrip("/")
                sep = "" if dest.endswith(":") else "/"
                rclone("copy", NOTEBOOKS, dest + sep + "notebooks", "--include", "*.[nN][oO][tT][eE][fF][uU][lL]")
                rclone("copy", PDF, dest + sep + "pdf", "--include", "*.pdf")
                destination_state = "ok"
            except Exception as e:
                destination_state = "error"
                errors.append(f"Nextcloud publish: {e}")
    except Exception as e:
        errors.append(str(e))
    partial_count = (drive_metrics or {}).get("partial",0) if "c" in locals() and c.get("drive_pdf_destination") else sum(m.get("conversion_status")=="partial" for m in manifest.values()) if "manifest" in locals() else 0
    status.update(state="error" if errors else ("degraded" if conversion_errors or partial_count else "idle"), phase="complete", completed_at=now(),
                  last_completed_request=request, converted=converted, unchanged=skipped,
                  source=source_state, nextcloud=destination_state, errors=errors, sync=sync_metrics,
                  drive_pdf_publish=drive_state, drive_pdf_metrics=drive_metrics,
                  conversion_error_count=len(conversion_errors), conversion_errors_file="state/conversion_report.json",
                  next_run_at=(dt.datetime.now(dt.timezone.utc)+dt.timedelta(seconds=interval)).isoformat(timespec="seconds"),
                  interval_seconds=interval)
    status["conversion_warning_count"] = partial_count
    status["conversion_backlog"] = sum(e.endswith(": deferred to next full cycle (conversion time budget)") for e in conversion_errors)
    atomic_json(STATE / "conversion_report.json", {"converted": converted, "unchanged": skipped, "errors": conversion_errors, "checked_at": now()})
    if not errors and not conversion_errors and not status["conversion_warning_count"]:
        status["last_success"] = status["completed_at"]
    atomic_json(STATE / "status.json", status)
    log(f"Cycle complete: source={source_state} nextcloud={destination_state} converted={converted} unchanged={skipped} errors={len(errors)} conversion_errors={len(conversion_errors)}")
    return status, interval

def stop(*_):
    global stopping
    stopping = True

def full_cycle_required(previous, manual, config_changed, converter_changed, last_audit, elapsed, audit_seconds, bridge):
    """A budget-deferred conversion is pending work, not an unchanged source."""
    return bool(manual or config_changed or converter_changed or previous.get("errors")
                or previous.get("conversion_backlog",0)>0 or not last_audit
                or elapsed>=audit_seconds or not bridge)

def run():
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    with (STATE / "worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        previous = read_json(STATE / "status.json", {})
        deadline = 0
        interval = 300
        last_audit = 0
        consecutive_errors = 0
        polls = 0
        last_config = None
        last_converter = None
        watch = reader = None
        import drive_pull, drive_route
        route = drive_route.Route()
        while not stopping:
            request = read_json(STATE / "request.json", {}).get("id")
            manual = request != previous.get("last_completed_request")
            wake = watch and watch.dirty.is_set() and not consecutive_errors
            if time.monotonic() >= deadline or manual or wake:
                entries = None
                enabled = False
                drive_pull.transport_failed.clear()
                try:
                    c, interval = config()
                    enabled = (c.get("rclone_failover") is True
                               and c.get("source")=="bridge:Noteful Backup"
                               and c.get("drive_pdf_destination")=="bridge:Noteful Converted PDFs")
                    if route.shared and not enabled:
                        drive_pull.BRIDGE = drive_route.PRIMARY
                        route = drive_route.Route()
                        last_audit = 0
                    if route.recover():
                        log("Dedicated Drive connection restored")
                        last_audit = 0
                        consecutive_errors = 0
                    if route.shared:
                        route.guard()
                        previous.update(change_feed="rclone_fallback",feed_mode="rclone_fallback",feed_wait_seconds=None,change_read_seconds=None)
                    previous.update(route.status())
                    if not route.shared and c.get("drive_changes") and c.get("source") == "bridge:Noteful Backup":
                        if watch is None:
                            from drive_watch import Watch, Reader
                            reader = Reader()
                            watch = Watch()
                            watch.configure(c.get("adaptive_polling") is True)
                            watch.start()
                        else:
                            watch.configure(c.get("adaptive_polling") is True)
                    elif watch:
                        watch.done.set()
                        watch = reader = None
                    if watch:
                        # Clear BEFORE reading. Any later edits stay pending across conversion.
                        pending = watch.dirty.is_set()
                        if pending:
                            watch.dirty.clear()
                        previous.update(watch.status())
                    converter_version = converter_fingerprint()
                    full = full_cycle_required(previous, manual, c != last_config,
                            converter_version != last_converter, last_audit,
                            time.monotonic()-last_audit, c.get("full_audit_seconds",300),
                            c.get("source","").startswith("bridge:"))
                    if not full:
                        from drive_pull import list_entries, fingerprint, index_fingerprint
                        t = time.monotonic()
                        if watch and watch.healthy and not pending:
                            previous.update(last_poll_at=now(),poll_mode="changes",
                                next_run_at=(dt.datetime.now(dt.timezone.utc)+dt.timedelta(seconds=interval)).isoformat(timespec="seconds"))
                            atomic_json(STATE / "status.json",previous)
                            deadline = time.monotonic()+interval
                            continue
                        entries = list_entries(c["source"])
                        snapshot = read_json(STATE / "drive_index.json", {})
                        unchanged = (snapshot.get("source") == c["source"]
                                     and fingerprint(entries) == index_fingerprint(snapshot.get("files",[])))
                        if unchanged:
                            polls += 1
                            previous.update(last_poll_at=now(), poll_mode="metadata_only",
                                            poll_duration_seconds=round(time.monotonic()-t,3),
                                            lightweight_polls=polls, interval_seconds=interval,
                                            next_run_at=(dt.datetime.now(dt.timezone.utc)+dt.timedelta(seconds=interval)).isoformat(timespec="seconds"))
                            atomic_json(STATE / "status.json", previous)
                            deadline = time.monotonic()+interval
                            consecutive_errors = 0
                            continue
                        # Only a changed notebook snapshot accelerates polling.
                        # Other Drive activity and our own PDF uploads stop above.
                        if watch:
                            watch.note_edit()
                    listing_seconds = round(time.monotonic()-t,3) if entries is not None else None
                    previous, interval = cycle(request, previous, interval, entries=entries, reader=reader)
                    if watch:
                        if previous.get("sync",{}).get("downloaded"):
                            watch.note_edit()
                        previous.update(watch.status())
                    previous["source_prelist_seconds"] = listing_seconds
                    previous.update(route.status())
                    if route.shared:
                        previous.update(change_feed="rclone_fallback",feed_mode="rclone_fallback",feed_wait_seconds=None,change_read_seconds=None)
                    previous.update(last_poll_at=now(), poll_mode="full", lightweight_polls=polls)
                    atomic_json(STATE / "status.json",previous)
                    last_audit = time.monotonic()
                    last_config = c
                    last_converter = converter_version
                except Exception as e:
                    previous.update(state="error",errors=[f"poll: {e}"],poll_mode="error",last_poll_at=now(),last_completed_request=request,completed_at=now())
                    atomic_json(STATE / "status.json",previous)
                    log(f"Polling failed: {e}")
                if enabled and previous.get("errors") and drive_pull.transport_failed.is_set() and not stopping:
                    if route.failover():
                        log("Verified shared rclone fallback. Reconciling from a new source listing")
                        last_audit = deadline = consecutive_errors = 0
                        previous.update(route.status(),change_feed="rclone_fallback",feed_mode="rclone_fallback",feed_wait_seconds=None)
                        atomic_json(STATE / "status.json", previous)
                        continue
                    previous.update(route.status())
                consecutive_errors = consecutive_errors + 1 if previous.get("errors") else 0
                delay = max(interval, min(300, 30 * 2**min(consecutive_errors-1, 4))) if consecutive_errors else interval
                if route.shared:
                    delay = min(delay, max(0, route.retry_at-time.monotonic()))
                deadline = time.monotonic() + delay
                if delay != interval:
                    previous["next_run_at"] = (dt.datetime.now(dt.timezone.utc)+dt.timedelta(seconds=delay)).isoformat(timespec="seconds")
                    previous["retry_delay_seconds"] = delay
                    atomic_json(STATE / "status.json", previous)
            if not stopping:
                time.sleep(.25)

def trigger(wait):
    # Serialize trigger creation, but never hold this lock while waiting.
    with (STATE / "trigger.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        request = uuid.uuid4().hex
        atomic_json(STATE / "request.json", {"id": request, "requested_at": now()})
    print(f"Requested immediate sync: {request}", flush=True)
    if not wait:
        return 0
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        status = read_json(STATE / "status.json", {})
        if status.get("last_completed_request") == request and status.get("state") != "running":
            print(json.dumps(status, indent=2))
            return 1 if status.get("errors") or (status.get("source") == "disabled" and status.get("conversion_error_count")) else 0
        if read_json(STATE / "request.json", {}).get("id") != request:
            print("Request coalesced with a newer manual trigger; inspect status.", file=sys.stderr)
            return 2
        time.sleep(1)
    print("Request still pending or running; inspect status.", file=sys.stderr)
    return 2

if __name__ == "__main__":
    os.umask(0o077)
    for p in (STATE, CONFIG.parent, NOTEBOOKS, PDF, HISTORY):
        p.mkdir(parents=True, exist_ok=True)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["run", "sync-now", "status"])
    p.add_argument("--wait", type=int, default=0, metavar="SECONDS")
    a = p.parse_args()
    if a.action == "run":
        run()
    elif a.action == "sync-now":
        sys.exit(trigger(max(0,a.wait)))
    else:
        print(json.dumps(read_json(STATE / "status.json", {"state": "not started"}), indent=2))
