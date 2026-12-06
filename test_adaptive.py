"""Check exact transition boundaries without waiting 15 minutes."""
from unittest.mock import patch
from drive_watch import Watch
w=Watch()
with patch('drive_watch.time.monotonic') as clock:
 clock.return_value=1000
 assert w.schedule()==('fixed',1)
 w.configure(True)
 assert w.schedule()==('idle',2)
 w.dirty.set()
 assert w.schedule()==('idle',2)
 w.note_edit()
 for elapsed,expected in [(0,('active',.5)),(299.99,('active',.5)),(300,('warm',1)),(899.99,('warm',1)),(900,('idle',2))]:
  clock.return_value=1000+elapsed
  assert w.schedule()==expected
 w.note_edit()
 clock.return_value+=299
 w.note_edit()
 clock.return_value+=2
 assert w.schedule()==('active',.5)
 assert w.status()['feed_wait_seconds'] is None
 w.healthy=True
 assert w.status()['feed_wait_seconds']==.5
 w.configure(False)
 assert w.schedule()==('fixed',1)
print('PASS transitions, activity reset, unrelated wake, fallback, fixed mode')
