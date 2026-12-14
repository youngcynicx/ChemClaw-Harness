"""Reproduce the original, bounded Split searches, including the post-replacement revision IDs."""
import os,json,sys,copy,re,collections,time
from roots import S,compile_campaign,digest,fallback_schedule,AuditSequence,plan_group,write_json
from chemclaw_v032.store import replay
from chemclaw_v032.motion import MotionBackend,MotionRejected
from chemclaw_v032.protocol import Rejected
from anchors import read,save,table
D=S.parent;V=D.parent/'ChemClaw_Harness_v0.3.2/evidence/matrix';T=S/'raw/ledger';T.mkdir(exist_ok=True)
os.environ['CHEM_PREFIX']='L'
def log(st):
    p=next((V/('split-'+st+'-r1')/'runs').iterdir())
    ev=[json.loads(l) for l in (p/'events.jsonl').open(encoding='utf8')]
    plan,layout,_=compile_campaign(dict(layout_id='split',strategy=st))
    assert layout==read(p/'layout.json')
    backend=MotionBackend('split')
    cumG=cumC=0
    n=0;rows=[];selected=[]
    with AuditSequence(backend,1,backend.scene_sha256,S/'raw/receipts') as audits:
        for ix,e in enumerate(ev):
            if e['kind']=='schedule.batch_replanned':
                target=next(g for g in plan['groups'] if g['id']==e['batch_id'])
                plan=fallback_schedule(plan,target,replay(ev[:ix]))
            if e['kind']!='layout.planning':continue
            if not e['group_id'].startswith('WORK-01'):break
            group=next(g for g in plan['groups'] if g['id']==e['group_id'])
            world=replay(ev[:ix+1]);n+=1
            assert world['scene_sha256']==backend.scene_sha256
            assert plan['devices']['planning']['max_preflights_per_group']==360
            assert plan['devices']['planning']['max_layout_candidates']==16
            after=next((i for i,a in enumerate(ev[ix+1:],ix+1) if a['kind']=='layout.planning'),len(ev))
            old=ev[ix+1:after]
            fails=[a['candidate'] for a in old if a['kind']=='layout.candidate_rejected']
            ok=[a for a in old if a['kind']=='layout.selected']
            oldact=[[a['step_id'],a['audit']['dense_preflight_sha256'],a['duration_s']] for a in old if a.get('trajectory')]
            audits.records=[];rej=[]
            def capture(phase,r):
                if phase=='rejected':rej.append(r)
            try:
                route,decision=plan_group(world,group,plan,layout,backend,MotionRejected,audits=audits,progress=capture)
            except Rejected as err:
                assert err.reason=='budget_exhausted' and not ok and not oldact
                if st=='B2':assert any(a['kind']=='schedule.batch_replanned' and a['rejection']['reason']==err.reason for a in old)
                else:
                    info=read(p/'final_world.json')['last_error']
                    assert info['reason']==err.reason
                G=err.details['preflights'];C=err.details['candidates'];act=[];status='budget_exhausted'
            else:
                assert len(ok)==1
                G=decision['preflights'];C=decision['candidates'];status='planned'
                assert G==ok[0]['decision']['preflights'] and C==ok[0]['decision']['candidates']
                act=[[x.step['id'],x.motion.audit['dense_preflight_sha256'],x.motion.frames[-1]['t_s']] for x in route]
                assert act==oldact
                selected+=act
            for x,y in zip(rej,fails,strict=True):
                compare=('candidate','preflights','reason','step_id','relocations','layout')
                assert all(digest(x[k])==digest(y[k]) for k in compare),[(k,x[k],y[k]) for k in compare if digest(x[k])!=digest(y[k])]
                if 'audit' in y['details']:
                    assert x['details']['audit']['dense_preflight_sha256']==y['details']['audit']['dense_preflight_sha256']
            cumG+=G;cumC+=C
            row=dict(strategy=st,run_id=p.name,planning_event=e['seq'],revision=world['world_revision'],group=group['id'],
                     root_width=plan['campaign_schedule']['batches']['WORK-01']['width'],G=G,C=C,cumulative_G=cumG,cumulative_C=cumC,
                     A=len(audits.records),complete_rejections=len(rej),outcome=status,steps=len(act),
                     before_sha256=digest(world),selected_sha256=digest(act) if act else '',exact_agreement=1)
            write_json(T/f'{st}-{n}.json',dict(summary=row,checks=audits.records,rejects=rej,selected=act))
            print(time.strftime('%T'),st,n,row['group'],G,C,status,len(act),flush=True)
            rows.append(row)
    if st=='B2':
        assert len(rows)==5
        before=read(S/'raw/roots/reset-split-B2-1-L.json')
        singles=[q for g in before['groups'] for q in g['accepted']]
        for a,b in zip(selected,singles,strict=True):
            assert a[1:]==b[1:] and a[0].replace('layout-r2-','layout-r0-')==b[0]
        assert sum(a!=b for a,b in zip(selected,singles))==3
    else:assert len(rows)==1
    return rows
if __name__=='__main__':
    rows=log('B1')+log('B2')
    save(D/'paper/supplement/S30_original_searches.csv',rows)
    old={a['run_id'] for a in table(D/'paper/supplement/S01_runs.csv')}
    applied=[r for r in table(D/'00_evidence/trajectories.csv') if r['run_id'] in old]
    assert len(applied)==9690
    save(D/'paper/supplement/S31_archived_paths.csv',applied)
    print('Raw-file joins',len(applied),flush=True)

