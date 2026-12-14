"""Two cold E requests with the same 360 calls and different candidate limits.
Use the opening experiment's model and overlay by resolving the full drivers
relative to that study. Retain every candidate record including the last rejection.
"""
from pathlib import Path
import sys,json,shutil
from anchors import read,save
from group_index import digest
from opening_trials import D as S,O
C=Path(__file__).resolve().parent
for name in ['full','full_post']:
    target=S/'code'/('cap_'+name+'.py')
    orig=C/(name+'.py')
    if not target.exists():shutil.copyfile(orig,target)
    assert target.read_bytes()==orig.read_bytes()
(S/'derived').mkdir(exist_ok=True)
sys.path.insert(0,str(S/'code'))
import cap_full as full
import cap_full_post as fp
import chemclaw_v032.planning as pln
assert fp.S==full.S==S and S/'model' in Path(pln.__file__).parents
rules=('16','44')
def key(rule):
    assert rule in rules
    return 'd0_xm30-B1-E-3-360-'+rule
def supplement(rule):
    k=key(rule)
    data=read(fp.index/k/'verified.json')
    a=data['summary']
    p=S/'raw/full'/k/'runs'/a['run_id']
    pl=read(p/'protocol.json')
    g=pl['groups'][0];first=g['step_ids']
    idx={s['id']:s for s in pl['steps']}
    z=idx[first[26]] if len(first)>=27 else {}
    assert len(set(first))==len(first) and all(idx[t]['group_id']==g['id'] for t in first)
    a.update(layout='d0_xm30',targets_sha256=digest(pl['targets']),first_members='+'.join(g['sample_ids']),
             first_operations=len(first),operation_27=z.get('kind',''),vial_27=z.get('vial_id',''),
             first_group_sha256=digest(g),first_steps_sha256=digest([idx[t] for t in first]))
    ev=[json.loads(s) for s in (p/'events.jsonl').read_text(encoding='utf8').splitlines()]
    ledger=[];total=0;child=0;curr=None;last=None;generated={}
    for e in ev:
        if e['kind']=='layout.planning':
            assert curr is None
            if not e['group_id'].startswith('WORK-01'):break
            child+=1;curr=e['group_id'];prev=0;local=0;generated={}
            continue
        if curr is None:continue
        start=e['kind']
        if start=='layout.candidate_generated':
            u=e['candidate']
            assert u['group_id']==curr
            generated[u['candidate']]=u
            continue
        elif start=='layout.candidate_rejected':
            t=e['candidate'];num=t['candidate'];what='rejected';why=t['reason']
        elif start=='layout.selected':
            t=e['decision'];num=t['candidates'];what='selected';why='selected'
            assert e['group_id']==t['group']==curr
        elif start=='campaign.failed':
            t=e['details'];num=t['candidates']
            if num==local:
                assert prev==t['preflights'] and e['reason']=='budget_exhausted' and local==int(rule)
                curr=None
                break
            what='interrupted';why=e['reason']
        else:continue
        local+=1
        assert local==num
        amount=t['preflights']-prev
        assert amount>0
        prev=t['preflights'];total+=amount
        layout=t.get('layout',{})
        if what!='interrupted':
            assert len(layout)==5
            if num in generated:assert generated[num]['layout']==layout
        ledger.append(dict(case=k,run_id=a['run_id'],event=e['seq'],child=child,group=curr,local=num,C=len(ledger)+1,
                           G_inc=amount,G=total,outcome=what,reason=why,step=t.get('step_id') or '',kind=t.get('kind') or '',
                           vial_id=t.get('vial_id') or '',moves=' '.join(u+'>'+d for u,d in t.get('relocations',[])),
                           layout_M01_to_M05=''.join(layout[m][1:] for m in sorted(layout))))
        if what!='rejected':curr=None
    assert curr is None and total==a['work_G'] and len(ledger)==a['work_C']
    data['ledger']=ledger
    return data
def join():
    all_runs=[supplement(rule) for rule in rules]
    for k,file in [('summary','S92_capacity_requests'),('paths','S93_capacity_paths'),('anchors','S94_capacity_markers'),
                   ('samples','S95_capacity_clocks'),('ledger','S96_capacity_events')]:
        items=[r for x in all_runs for r in ([x[k]] if k=='summary' else x[k])]
        assert items
        save(O/(file+'.csv'),items)
        print(file,len(items))
if __name__=='__main__':
    if sys.argv[1]=='trial':
        full.run(key(sys.argv[2]),3)
    elif sys.argv[1]=='check':
        for u in sys.argv[2:]:
            fp.inspect(key(u))
            q=supplement(u)
            print(u,len(q['ledger']),q['ledger'][-1],flush=True)
    elif sys.argv[1]=='join':join()
    else:raise SystemExit('Use check 16 44 after both runs, then join.')

