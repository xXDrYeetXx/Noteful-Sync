"""Read-only Drive wakeups. No persisted cursor or authority over backups."""
import configparser
import http.client
import json
import threading
import time
from urllib.parse import urlencode, quote
import drive_pull

class Reader:
    def __init__(self):
        self.conn = http.client.HTTPSConnection("www.googleapis.com", timeout=5)

    def get(self, path, limit=None, **params):
        # Background reads stay on the dedicated account during a route switch.
        if (drive_pull.PRIMARY / "rclone.conf").stat().st_mode & 0o077:
            raise RuntimeError("Unsafe Drive credential permissions")
        cfg = configparser.RawConfigParser()
        cfg.read(drive_pull.PRIMARY / "rclone.conf")
        token = json.loads(cfg["bridge"]["token"])["access_token"]
        try:
            self.conn.request("GET", "/drive/v3/"+path+"?"+urlencode(params),
                              headers={"Authorization":"Bearer "+token})
            response = self.conn.getresponse()
            if response.status != 200:
                raise OSError("Drive read HTTP %d" % response.status)
            if limit is None:
                return response.read()
            data = response.read(limit+1)
            if len(data)>limit:
                raise ValueError("Unexpected size")
            return data
        except Exception:
            self.conn.close()
            raise

    def start(self):
        return json.loads(self.get("changes/startPageToken"))["startPageToken"]

    def check(self, cursor):
        page = json.loads(self.get("changes", pageToken=cursor,
                          fields="nextPageToken,newStartPageToken,changes(changeType)"))
        return page.get("nextPageToken") or page["newStartPageToken"], bool(page.get("changes"))

class Watch(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.dirty = threading.Event()
        self.done = threading.Event()
        self.healthy = False
        self.duration = None
        self.failures = 0
        self.adaptive = False
        self.last_edit = float("-inf")

    def configure(self, enabled):
        self.adaptive = enabled

    def note_edit(self):
        self.last_edit = time.monotonic()

    def schedule(self):
        if not self.adaptive:
            return "fixed", 1.0
        age = time.monotonic() - self.last_edit
        if age < 300:
            return "active", 0.5
        if age < 900:
            return "warm", 1.0
        return "idle", 2.0

    def status(self):
        mode, delay = self.schedule()
        return dict(change_feed="connected" if self.healthy else "fallback",
                    change_read_seconds=self.duration, feed_failures=self.failures,
                    feed_mode=mode if self.healthy else "fallback",
                    feed_wait_seconds=delay if self.healthy else None)

    def run(self):
        reader = Reader()
        while not self.done.is_set():
            try:
                cursor = reader.start()
                # Reconcile after acquiring a token, including on reconnect.
                self.dirty.set()
                self.healthy = True
                while not self.done.wait(self.schedule()[1]):
                    t = time.monotonic()
                    cursor, changed = reader.check(cursor)
                    self.duration = round(time.monotonic()-t,3)
                    self.failures = 0
                    if changed:
                        self.dirty.set()
            except Exception:
                self.healthy = False
                self.failures += 1
                self.done.wait(min(300,30*2**min(4,self.failures-1)))
        reader.conn.close()
