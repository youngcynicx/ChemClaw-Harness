"""Extract only the applied movements in the final Grid B2 group with their event labels."""
from anchors import read,save,table,close
from pathlib import Path
import json,csv,sys,collections
S=Path(__file__).resolve().parents[1]
out=S.parent/'paper/supplement'
def suffix(case):
    checked=read(S/'derived/integrated'/case/'verified.json')
    p=S/'raw/integrated'/case/'runs'/checked['summary']['run_id']
    raw=[json.loads(x) for x in (p/'events.jsonl').open(encoding='utf8')]
    byseq={t['seq']:t for t in raw}
    frames=checked['paths']
    steps=[t for t in frames if t['step'].startswith('CHAR-03')]
    assert steps==frames[-len(steps):]
    starts={r['event']:r for r in checked['anchors'] if r['anchor']=='draw'}
    start=steps[0]['campaign_s']-steps[0]['duration_s']
    for i,entry in enumerate(steps):
        e=byseq[entry['seq']]
        assert e['step_id']==entry['step'] and e['kind']==entry['kind'] and e['trajectory_sha256']==entry['compressed_sha256']
        sid=e['operated_vial_id'] or ''
        batch=e['batch_id']
        t=e['campaign_time_s'];a=t-e['duration_s']
        close(a,steps[i-1]['campaign_s'] if i else start)
        anchor=starts.get(entry['seq'])
        if anchor:
            close(anchor['reconstructed_s'],e['pump_time_s'])
            assert sid=='V-'+anchor['sample'] and e['kind']=='liquid.aspirate.committed'
        yield dict(case=case,run_id=e['run_id'],index=entry['index'],seq=entry['seq'],batch=batch,step=entry['step'],
              kind=e['kind'],subject=e['subject_id'],vial=sid,tip=e['tip_id'] or '',origin_s=start,
              start_s=a,end_s=t,duration_s=e['duration_s'],draw=anchor['sample'] if anchor else '',
              withdrawal_s=anchor['reconstructed_s'] if anchor else '',frames_sha256=entry['frames_sha256'])
if __name__=='__main__':
    rows=[]
    for tag in ('L0','P0','L1','P1'):
        c='grid-B2-'+tag
        f=S/'derived/integrated'/c/'verified.json'
        if '--partial' in sys.argv and not f.exists():continue
        a=list(suffix(c));rows+=a
        print(c,len(a),a[0]['origin_s'],[(r['draw'],round(r['withdrawal_s']-r['origin_s'],5)) for r in a if r['draw']])
    save(out/'S49_grid_actions.csv',rows)

