"""No network. Exercise actual scheduler with revisions arriving during publication."""
import tempfile,time,json
from pathlib import Path
from unittest.mock import patch
import worker as w,drive_watch as dw,drive_pull as d
watch=dw.Watch()
watch.healthy=True
watch.start=lambda: None
snapshots=[]
cycles=[]
def listing(source):
 snapshots.append(time.monotonic())
 return [dict(Path='sample.noteful',ID='latest',Size=10)]
def cycle(request,previous,interval,entries=None,reader=None):
 cycles.append(time.monotonic())
 if len(cycles)==1:
  for _ in range(100):watch.dirty.set()
 else:
  assert entries[0]['ID']=='latest'
  w.stopping=True
 return {'last_completed_request':request},interval
with tempfile.TemporaryDirectory() as tmp:
 w.STATE=Path(tmp)
 with patch.object(dw,'Watch',return_value=watch),patch.object(w,'cycle',cycle),patch.object(d,'list_entries',listing),patch.object(w,'config',return_value=({'source':'bridge:Noteful Backup','drive_changes':True},5)):
  w.run()
 assert len(snapshots)==1 and len(cycles)==2 and cycles[1]-cycles[0]<1
 print('PASS 100 signals, one follow-up listing after',round(cycles[1]-cycles[0],3),'seconds')
