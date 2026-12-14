"""Retain the one pre-application serialization fault and link the extra clearance test to its separate run."""
from pathlib import Path
import sys,json
from anchors import read,save,table,sha
S=Path(__file__).resolve().parents[1]
out=S.parent/'paper/supplement'
key='split-B1-P-3-360-16'
def technical():
    d=S/'positive';p=d/'raw/full'/key
    v=read(p/'validation.json')
    rid=v['run_id']
    ev=[json.loads(l) for l in (p/'runs'/rid/'events.jsonl').open(encoding='utf8')]
    m=read(d/'observations/001_1.json')
    assert sha((d/'code/positive_first_attempt.py').read_bytes())==m['additional_source']
    assert len(ev)==v['event_count']==32 and v['status']=='failed' and v['audited_paths']==0
    assert not any(e.get('trajectory') or e['kind']=='skill.intent' for e in ev)
    assert v['checks']['no_pending_intent'] and v['checks']['event_replay']
    assert 'ndarray' in v['error']['reason']
    c=read(S/'positive_checked/observations/001_1.json')
    diff={k for k in m if m[k]!=c[k]}
    assert diff<={'additional_source','additional_seconds'}
    data=dict(run_id=rid,phase='auxiliary opening test',status='technical_interruption',events=len(ev),
          intents=0,applied=0,completed=v['progress']['completed_steps'],pending=0,replay_exact=1,
          recorded_error=v['error']['reason'],source_sha256=m['additional_source'],corrected_source_sha256=c['additional_source'],
          observed_trace=m['trace'],bound_mm=m['minimum_bound_mm'],corrected_first_measure_match=1,
          validation_sha256=sha((p/'validation.json').read_bytes()),used_for_outcomes=0)
    save(out/'S58_technical.csv',[data])
    print('Logged technical interruption before any movement. Shared opening bounds match.')
def mirror():
    d=S/'positive_checked/derived/full'/key
    a=read(d/'verified.json')
    for k,file in [('summary','S54_positive_campaign'),('paths','S55_positive_paths'),('anchors','S56_positive_markers'),('samples','S57_positive_clocks')]:
        entries=[a[k]] if k=='summary' else a[k]
        if entries:
            assert all(t['case']==key for t in entries)
            save(out/(file+'.csv'),[{**t,'case':'split-B1-Pgap-3-360-16'} for t in entries])
if __name__=='__main__':
    if '--pilot' in sys.argv:technical()
    if '--positive' in sys.argv:mirror()

