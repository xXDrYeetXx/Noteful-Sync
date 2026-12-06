"""Budget deferral must force another full conversion cycle."""
from worker import full_cycle_required
def full(state,elapsed=5,**kwargs):
    args=dict(manual=False,config_changed=False,converter_changed=False,last_audit=100,
              elapsed=elapsed,audit_seconds=300,bridge=True)
    args.update(kwargs)
    return full_cycle_required(state,**args)
assert not full({})
assert full({'conversion_backlog':20})
assert full({'conversion_backlog':1})
assert not full({'conversion_backlog':0,'conversion_error_count':1})
assert full({'errors':['source unavailable']})
assert full({},elapsed=300)
assert full({},manual=True)
assert full({},converter_changed=True)
print('PASS: deferred conversion bypasses metadata-only polling until backlog drains; ordinary cached failures do not force a tight loop')
