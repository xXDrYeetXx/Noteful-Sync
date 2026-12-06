"""Exercise the real scheduler in temporary state, without cloud writes."""
import json,subprocess,tempfile,time
from pathlib import Path
from unittest.mock import patch
import drive_pull as d,drive_route as r,worker as w
real_cycle=w.cycle
cfg=dict(source='bridge:Noteful Backup',drive_pdf_destination='bridge:Noteful Converted PDFs',rclone_failover=True)
with tempfile.TemporaryDirectory() as t:
 w.STATE=Path(t)
 r.PRIMARY=d.BRIDGE=d.PRIMARY=w.STATE/'primary';r.SHARED=w.STATE/'fallback';r.PIN=r.PRIMARY/'identity.sha256'
 for base in (r.PRIMARY,r.SHARED):
  base.mkdir();(base/'rclone.conf').touch();(base/'rclone.conf').chmod(0o600)
 r.PIN.write_text('expected')
 order=[]
 def cycle(req,prev,interval,**kw):
  order.append(d.BRIDGE)
  if len(order)==1:
   with patch.object(subprocess,'run',side_effect=subprocess.CalledProcessError(1,['rclone'])):
    return real_cycle(req,prev,interval,**kw)
  if len(order)==3:w.stopping=True
  return {'errors':[],'last_completed_request':req},0
 def recover(self):
  if self.shared and len(order)==2:self.retry_at=0
  return original(self)
 original=r.Route.recover
 with patch.object(w,'config',return_value=(cfg,5)),patch.object(w,'cycle',cycle),patch.object(r,'verify'),patch.object(r.Route,'recover',recover):
  w.run()
 assert order==[r.PRIMARY,r.SHARED,r.PRIMARY],order
 assert json.load(open(w.STATE/'status.json'))['drive_switches']==2
 with patch.object(r,'identity',return_value='wrong'):
  assert not r.Route().failover() and d.BRIDGE==r.PRIMARY
 with patch.object(r,'identity',side_effect=TimeoutError):
  assert not r.Route().failover() and d.BRIDGE==r.PRIMARY
 print('PASS: failed primary, fresh fallback cycle, automatic return, wrong identity and unavailable secondary rejected')
