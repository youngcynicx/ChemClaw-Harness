"""Offline index of final definitions, keyed by run. A compiled definition may include unexecuted work."""
from pathlib import Path
from collections import Counter
import json,sys
from anchors import save,read,table,sha
D=Path(__file__).resolve().parents[2];T=D/'study';O=D/'paper/supplement'
def digest(x):return sha(json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf8'))
def groups(a,n):
    key=a['case'];rid=a['run_id']
    if n==1:p=D.parent/a['path']
    if n in (13,33):p=T/'raw'/('full' if n==13 else 'integrated')/key/'runs'/rid
    if n==54:p=T/'positive_checked/raw/full/split-B1-P-3-360-16/runs'/rid
    pl=read(p/'protocol.json');w=read(p/'final_world.json')
    assert a['status']==w['status'] and w['run_id']==rid
    steps={s['id']:s for s in pl['steps']}
    assert len(steps)==len(pl['steps'])
    done=set(w['done'])
    allgroups=pl['groups']
    union=[s for g in allgroups for s in g['step_ids']]
    assert len(union)==len(set(union))==len(steps) and set(union)==set(steps)
    assert len(done)==len(w['done'])
    assert all(k in steps or '-layout-r' in k for k in done)
    kinematics=sum(1 for h in done if h not in steps or steps[h]['kind']!='archive')
    assert kinematics==int(a['paths']),(a['case'],kinematics)
    for i,g in enumerate(allgroups,1):
        ids=set(g['step_ids']);ops=[v for s,v in steps.items() if s in ids]
        members=g.get('sample_ids') or [g['sample_id']]
        assert len(members)==len(set(members))
        completed=len(ids&done)
        actual=[r for r in ops if r['id'] in done]
        kinds=Counter(t['kind'] for t in ops)
        yield dict(series={1:'archive',13:'fixed',33:'integrated',54:'extra'}[n],case=key,run_id=rid,rule=a.get('policy',''),
                   status=w['status'],timing_flag=int(bool(pl.get('campaign_schedule',{}).get('reaction_aware'))),
                   ordinal=i,group=g['id'],root=g.get('batch_root') or g['id'],phase=g['phase'],
                   members=' '.join(members),width=len(members),requires=' '.join(g['requires']),
                   steps=len(ops),completed_steps=completed,committed_tips=sum(v['kind']=='attach_tip' for v in actual),
                   committed_archives=sum(v['kind']=='archive' for v in actual),
                   tip_count=kinds['attach_tip'],archive_count=kinds['archive'],opens=kinds['open_vial'],closes=kinds['close_vial'],
                   ejections=kinds['eject_tip'],aspirations=kinds['aspirate'],dispenses=kinds['dispense'],mixes=kinds['mix'],
                   other=len(ops)-sum(kinds[t] for t in ('attach_tip','archive','open_vial','close_vial','eject_tip','aspirate','dispense','mix')),
                   tip_ids=' '.join(str(h.get('tip_id','')) for h in ops if h['kind']=='attach_tip'),
                   group_sha256=digest(g),steps_sha256=digest(ops),targets_sha256=digest(pl['targets']),
                   compiled_sha256=sha((p/'protocol.json').read_bytes()))
def main():
    rows=[]
    for n in (1,13,33,54):
        files=list(O.glob(f'S{n:02d}_*.csv'))
        if not files and '--partial' in sys.argv:continue
        for a in table(files[0]):
            r=list(groups(a,n))
            assert sum(z['committed_tips'] for z in r)==int(a['tips']),(a['case'],a['tips'])
            assert all(z['steps']==z['completed_steps'] for z in r)==(a['status']=='completed'),a['case']
            rows+=r
    print(len(rows),'groups',len({r['run_id'] for r in rows}),'requests')
    print('Target digests',Counter(x['targets_sha256'] for x in rows))
    if '--partial' not in sys.argv:assert len({r['run_id'] for r in rows})==52
    save(O/'S59_groups.csv',rows)
if __name__=='__main__':main()

