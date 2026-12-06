"""Select a verified Drive connection between cycles. Never retry a write in place."""
import configparser
import hashlib
import http.client
import json
import os
from pathlib import Path
import subprocess
import time
import drive_pull

PRIMARY = drive_pull.BRIDGE
SHARED = Path(os.environ.get('NOTEFUL_FALLBACK_BRIDGE', str(PRIMARY.parent / 'fallback-drive')))
PIN = PRIMARY / 'identity.sha256'
FOLDERS = ('Noteful Backup','Noteful Converted PDFs')

def identity(base):
    cfg = base/'rclone.conf'
    if cfg.stat().st_mode & 0o077:
        raise RuntimeError('Unsafe Drive credential permissions')
    # Let rclone refresh its own token before asking Drive for account identity.
    result = subprocess.run([str(base/'rclone'),'--config',str(cfg),'--low-level-retries','1',
        '--retries','1','lsjson','bridge:','--max-depth','1','--dirs-only'],
        capture_output=True,check=True,timeout=10)
    rows = json.loads(result.stdout)
    ids = []
    for name in FOLDERS:
        matches = [x.get('ID') for x in rows if x['Name']==name and x.get('IsDir')]
        if len(matches)!=1 or not matches[0]:
            raise RuntimeError('Missing or ambiguous Drive folder')
        ids.append(matches[0])
    config=configparser.RawConfigParser()
    config.read(cfg)
    token=json.loads(config['bridge']['token'])['access_token']
    conn=http.client.HTTPSConnection('www.googleapis.com',timeout=5)
    try:
        conn.request('GET','/drive/v3/about?fields=user(permissionId)',
                     headers={'Authorization':'Bearer '+token})
        response=conn.getresponse()
        if response.status!=200:
            raise RuntimeError('Cannot confirm Drive account')
        account=json.loads(response.read())['user']['permissionId']
        if not account:
            raise RuntimeError('Missing Drive account ID')
    finally:
        conn.close()
    return hashlib.sha256(json.dumps([account,*ids]).encode()).hexdigest()

def verify(base):
    if identity(base)!=PIN.read_text().strip():
        raise RuntimeError('Drive identity mismatch, refusing switch')

class Route:
    def __init__(self):
        self.shared=False
        self.retry_at=0
        self.reason=None
        self.switches=0

    def select(self, shared):
        base=SHARED if shared else PRIMARY
        verify(base)
        stamp=(base/"rclone.conf").stat()
        self.stamp=(stamp.st_ino,stamp.st_mtime_ns)
        drive_pull.BRIDGE=base
        self.shared=shared
        self.retry_at=time.monotonic()+60
        self.switches+=1
        self.reason=None

    def recover(self):
        if self.shared and time.monotonic()>=self.retry_at:
            try:
                self.select(False)
                return True
            except Exception as exc:
                self.reason='Primary probe failed: '+type(exc).__name__
                self.retry_at=time.monotonic()+60
        return False

    def failover(self):
        if self.shared:
            return False
        try:
            self.select(True)
            return True
        except Exception as exc:
            self.reason='Fallback unavailable: '+type(exc).__name__
            return False

    def status(self):
        return dict(drive_connection='shared_fallback' if self.shared else 'dedicated',
                    drive_switches=self.switches,drive_probe_error=self.reason)

    def guard(self):
        # Recheck if another consumer refreshed or replaced the shared config.
        stamp = (SHARED/'rclone.conf').stat()
        if (stamp.st_ino,stamp.st_mtime_ns)!=self.stamp:
            verify(SHARED)
            self.stamp=(stamp.st_ino,stamp.st_mtime_ns)
