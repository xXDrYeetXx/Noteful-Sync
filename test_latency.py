"""Exercise changed-source publication without cloud access."""
import json,hashlib,shutil,tempfile,subprocess,threading
from pathlib import Path
from unittest.mock import patch
import worker as w,drive_pull as d,drive_publish as pub
from drive_watch import Reader,Watch
root=Path.cwd()
from synthetic_fixture import fixture
from tempfile import TemporaryDirectory
fixture_dir=TemporaryDirectory()
source=Path(fixture_dir.name)/'synthetic.noteful'
fixture(source,50)
data=source.read_bytes()
entry=dict(Path='Example.noteful',ID='synthetic-id',Size=len(data),Hashes={'md5':hashlib.md5(data).hexdigest()},ModTime='2026-01-01T00:00:00Z')
real=subprocess.run
files={}
def item(k):
 data=files[k]
 return dict(Path=k,Size=len(data),Hashes={'md5':hashlib.md5(data).hexdigest()},ID='dest')
def fake(cmd,**kw):
 if cmd[0]==w.sys.executable:return real(cmd,**kw)
 if 'lsjson' in cmd:
  result=item(Path(cmd[cmd.index('lsjson')+1]).name) if '--stat' in cmd else [item(k) for k in files]
  return subprocess.CompletedProcess(cmd,0,json.dumps(result).encode())
 if 'copy' in cmd:
  for k in Path(cmd[cmd.index('--files-from-raw')+1]).read_text().splitlines(): files[k]=(w.PDF/k).read_bytes()
 elif 'copyto' in cmd:files[Path(cmd[cmd.index('copyto')+2]).name]=Path(cmd[cmd.index('copyto')+1]).read_bytes()
 elif 'copyid' in cmd:shutil.copy(source,cmd[-1])
 else:raise AssertionError(cmd)
 return subprocess.CompletedProcess(cmd,0)
with tempfile.TemporaryDirectory() as t,patch.object(subprocess,'run',fake):
 p=Path(t)
 w.STATE=p/'state';w.NOTEBOOKS=p/'notes';w.PDF=p/'pdf';w.HISTORY=p/'history'
 for x in (w.STATE,w.NOTEBOOKS,w.PDF,w.HISTORY):x.mkdir()
 w.CONFIG=p/'settings.json'
 w.CONFIG.write_text(json.dumps(dict(source='bridge:Noteful Backup',drive_pdf_destination='bridge:Noteful Converted PDFs',interval_seconds=5)))
 bridge=p/'bridge';bridge.mkdir()
 cfg=bridge/'rclone.conf';cfg.touch();cfg.chmod(0o600)
 d.BRIDGE=d.PRIMARY=bridge
 r=Reader()
 with patch.object(r,'get',return_value=b'corrupt'):
  status,_=w.cycle('a',{},5,[entry],r)
 assert not status['errors'] and status['drive_pdf_metrics']['current']==1,status
 assert status["drive_pdf_metrics"]["preview"]["uploaded"] and len(files)==5 and 'latest_note.pdf' in files and "latest-two.png" in files and "recent.json" in files and json.loads(files['notebook-index.json'])['notebooks'][0]['pdf_drive_id']=='dest'
 assert files['latest_note.pdf']==next(w.PDF.rglob('*.pdf')).read_bytes()
 meta=json.loads(files['recent.json']); assert meta['latest_pdf_md5']==hashlib.md5(files['latest_note.pdf']).hexdigest() and meta['latest_pdf_status']=='current'
 status,_=w.cycle('b',status,5,[entry],r)
 assert not status["drive_pdf_metrics"]["preview"]["uploaded"] and not status['drive_pdf_metrics']['preview']['pdf_uploaded'] and not status['drive_pdf_metrics']['preview']['metadata_uploaded'] and status['unchanged']==1 and not status['drive_pdf_metrics']['index_uploaded']
 # Publish a new revision with one unsupported active element.
 fixture(source,50,shape=99)
 data=source.read_bytes()
 changed=dict(entry,Size=len(data),Hashes={'md5':hashlib.md5(data).hexdigest()},ModTime='2026-01-01T00:00:01Z')
 with patch.object(r,'get',return_value=b'corrupt'):
  status,_=w.cycle('partial',status,5,[changed],r)
 assert status['state']=='degraded' and status['conversion_warning_count']==1 and status['conversion_error_count']==0,status
 assert status['drive_pdf_metrics']['partial']==1 and status['drive_pdf_metrics']['current']==0,status
 meta=json.loads(files['recent.json'])
 assert meta['status']==meta['latest_pdf_status']=='partial' and meta['warnings']
 assert b'"status": "partial"' in files['latest-two.png']
 assert json.loads(files['notebook-index.json'])['notebooks'][0]['status']=='partial'
 import fitz
 with fitz.open(stream=files['latest_note.pdf'],filetype='pdf') as doc:assert 'PARTIAL CONVERSION' in doc[0].get_text()
 status,_=w.cycle('partial-unchanged',status,5,[changed],r)
 assert status['unchanged']==1 and status['conversion_warning_count']==1 and not status['drive_pdf_metrics']['preview']['uploaded']
 fixture(source,60);data=source.read_bytes()
 recovered=dict(entry,Size=len(data),Hashes={'md5':hashlib.md5(data).hexdigest()},ModTime='2026-01-01T00:00:02Z')
 with patch.object(r,'get',return_value=b'corrupt'):
  status,_=w.cycle('recovered',status,5,[recovered],r)
 assert status['state']=='idle' and status['drive_pdf_metrics']['current']==1 and status['conversion_warning_count']==0,status
 assert json.loads(files['recent.json'])['status']=='current'
 with patch.object(r,'get',side_effect=[b'{"nextPageToken":"2","changes":[{}]}',b'{"newStartPageToken":"3"}']):
  assert r.check('1')==('2',True) and r.check('2')==('3',False)
 print('PASS: bad media fallback, isolated publication, index, unchanged repeat and pagination')
