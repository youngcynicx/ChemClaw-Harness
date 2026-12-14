"""2x2 isolation of first-operation checks and the loaded-open distance screen.
Each cell starts at an actual, pre-replacement B2 checkpoint. No steps are applied.
"""
import sys,json,os,difflib,copy,time,collections,importlib.util
from pathlib import Path
from roots import S,compile_campaign,digest,AuditSequence,project_step,total,write_json,fallback_schedule
from anchors import read,save,sha
from chemclaw_v032 import planning
from chemclaw_v032.store import replay
from chemclaw_v032.motion import MotionBackend,MotionRejected,pump_offset
from chemclaw_v032.protocol import Rejected
D=S.parent;V=D.parent/'ChemClaw_Harness_v0.3.2/evidence'
T=S/'raw/checkpoints';T.mkdir(exist_ok=True)
def overlay():
    src=Path(planning.__file__).read_text(encoding='utf8')
    other=src
    for a,b in [('group.get("batch_root") == "WORK-01" and gate in','gate in'),
                ('plan.get("campaign_schedule", {}).get("strategy") == "B1" else ())',
                 'os.environ.get("CHEM_DISTANCE") == "1" else ())')]:
        assert other.count(a)==1
        other=other.replace(a,b)
    f=S/'derived/checkpoint_planning.py'
    f.write_text(other,encoding='utf8')
    delta=''.join(difflib.unified_diff(src.splitlines(True),other.splitlines(True),'a/planning.py','b/planning.py'))
    (S/'code/checkpoint.diff').write_text(delta,encoding='utf8')
    spec=importlib.util.spec_from_file_location('chemclaw_v032.checkpoint_planning',f)
    module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module;spec.loader.exec_module(module)
    return module,sha(f.read_bytes())
class Receipts(AuditSequence):
    def _cached(self,h):
        f,rec=super()._cached(h)
        if rec is not None:return f,rec
        ext=V/'audit-cache'/f.name
        if ext.is_file():
            data=read(ext)
            assert data['namespace']==self.cache_namespace and data['dense_preflight_sha256']==h
            assert data['status'] in ('passed','failed')
            self.imports.append((f.stem,sha(ext.read_bytes())))
            return f,data
        return f,None
def extract(loc):
    p=next((V/'matrix'/(loc+'-B2-r1')/'runs').iterdir())
    ev=[json.loads(line) for line in (p/'events.jsonl').open(encoding='utf8')]
    plan,layout,_=compile_campaign(dict(layout_id=loc,strategy='B2'))
    assert layout==read(p/'layout.json')
    seen=set()
    for k,e in enumerate(ev):
        if e['kind']=='schedule.batch_replanned':
            g=next(a for a in plan['groups'] if a['id']==e['batch_id'])
            plan=fallback_schedule(plan,g,replay(ev[:k]))
            assert plan and plan['campaign_schedule']['batches'][g['batch_root']]==e['replacement']
        if e['kind']!='layout.planning':continue
        g=next(a for a in plan['groups'] if a['id']==e['group_id'])
        root=g.get('batch_root')
        if not root or root in seen:continue
        seen.add(root)
        assert g['id']==root and plan['campaign_schedule']['batches'][root]['width']==3
        w=replay(ev[:k+1])
        assert not set(g['step_ids'])&set(w['done'])
        assert all(x in w['done'] for x in g['requires'])
        end=next(i for i in range(k+1,len(ev)) if ev[i]['kind'] in ('layout.selected','schedule.batch_replanned'))
        history=dict(rejects=[t['candidate'] for t in ev[k+1:end] if t['kind']=='layout.candidate_rejected'],accepted=[])
        outcome=ev[end]
        if outcome['kind']=='layout.selected':
            decision=outcome['decision']
            history.update(G=decision['preflights'],C=decision['candidates'],planned=1)
            for a in ev[end+1:]:
                if a['kind']=='layout.planning':break
                if a.get('trajectory'):
                    history['accepted'].append([a['step_id'],a['audit']['dense_preflight_sha256'],a['duration_s']])
            assert history['accepted']
        else:
            assert outcome['rejection']['reason']=='budget_exhausted'
            history.update(G=360,C=len(history['rejects'])+1,planned=0)
        yield (loc,p.name,k+1,plan,layout,w,g,history)
    assert len(seen)==7 and plan==read(p/'protocol.json')
def run(state,gate,screen):
    loc,rid,seq,orig,layout,w,g,hist=state
    key=f"{loc}-{g['id']}-{gate}{screen}"
    f=T/(key+'.json')
    if f.is_file():
        entry=read(f)
        assert entry['summary']['overlay']==delta and entry['summary']['before']==digest(w)
        return entry
    print(time.strftime('%T'),key,'start',flush=True)
    os.environ['CHEM_PREFIX']=gate;os.environ['CHEM_DISTANCE']=str(screen)
    plan=copy.deepcopy(orig)
    plan['devices']['planning'].update(max_preflights_per_group=1080,max_layout_candidates=16)
    b=MotionBackend(loc)
    assert b.scene_sha256==w['scene_sha256']
    generated=[];fail=[];acc=[];gen=b.generate;scene=digest(w)
    def generate(step,before,after):
        generated.append(step['id'])
        return gen(step,before,after)
    b.generate=generate
    with Receipts(b,1,b.scene_sha256,T/'cache') as checks:
        checks.records=[];checks.imports=[]
        def progress(phase,rec):
            if phase=='rejected':
                d=rec['details']
                fail.append(dict(key=key,candidate=rec['candidate'],G=rec['preflights'],A=len(checks.records),
                                 step_id=rec['step_id'],kind=rec['kind'],reason=rec['reason'],check=d.get('kind',''),
                                 straight_distance_m=d.get('straight_distance_m',''),
                                 layout=''.join(rec['layout'][k][1:] for k in sorted(rec['layout']))))
                assert len(generated)==rec['preflights']
        try:
            route,decision=cp.plan_group(w,g,plan,layout,b,MotionRejected,audits=checks,progress=progress)
        except Rejected as err:
            assert err.reason in ('budget_exhausted','no_complete_skill_chain_within_candidate_model','no_geometric_layout_within_move_budget'),err.reason
            G=err.details.get('preflights',0);C=err.details.get('candidates',0);ok=0;reason=err.reason
        else:
            G=decision['preflights'];C=decision['candidates'];ok=1;reason='planned'
            after=w
            for q in route:
                step=q.step
                if q.motion is None:
                    assert step['kind']=='archive'
                    after=project_step(after,step,plan,layout)
                    continue
                assert q.motion.audit['status']=='passed'
                dur=q.motion.frames[-1]['t_s']
                after=project_step(after,step,plan,layout,duration_s=dur,pump_offset_s=pump_offset(step,q.motion.frames))
                after['motion_checkpoint']=b.checkpoint(q.motion)
                acc.append([step['id'],q.motion.audit['dense_preflight_sha256'],dur])
            assert total(after)==total(w) and set(g['step_ids'])<=set(after['done'])
        assert len(generated)==G and digest(w)==scene
        verified=''
        if gate=='L' and screen==0:
            assert len(fail)>=len(hist['rejects'])
            for x,y in zip(fail,hist['rejects']):
                assert x['G']==y['preflights'] and all(x[k]==y[k] for k in ('candidate','step_id','reason')),(key,x,y['reason'])
            if hist['planned']:
                assert ok and hist['G']==G and hist['C']==C and hist['accepted']==acc,(key,len(hist['accepted']),len(acc))
            else:assert G>360 or (not ok and C==16)
            verified=1
        r=dict(key=key,layout=loc,run_id=rid,seq=seq,group=g['id'],first=g['step_ids'][0],gate=gate,D=screen,
               G=G,C=C,A=len(checks.records),logical_poses=sum(h['n']+h['extra'] for h in checks.records),
               hits=sum(h['hit'] for h in checks.records),archive_hits=len(checks.imports),screens=sum(a['reason']=='loaded_open_vial_route_screen' for a in fail),
               planned=ok,within_360_16=int(ok and G<=360 and C<=16),reason=reason,steps=len(acc),prefix_sha256=digest(acc) if ok else '',
               before=scene,program=digest(orig),scene=w['scene_sha256'],overlay=delta,original_G=hist['G'],original_C=hist['C'],
               original_accepted=hist['planned'],original_agreement=verified)
        data=dict(summary=r,rejects=fail,imports=checks.imports,checks=checks.records,accepted=acc)
        write_json(f,data)
        print(time.strftime('%T'),key,reason,G,C,r['A'],r['screens'],r['archive_hits'],r['prefix_sha256'][:8],flush=True)
        return data
def combine():
    rows=[];rej=[];groups=collections.defaultdict(list)
    for p in sorted(T.glob('*.json')):
        a=read(p);r=a['summary'];rows.append(r);rej+=a['rejects']
        groups[r['layout'],r['group']].append(r)
    for k,items in groups.items():
        assert all(len({a[c] for a in items})==1 for c in ('before','scene','program'))
        accepted=[r for r in items if r['planned']]
        if len({r['prefix_sha256'] for r in accepted})>1:print('DIFFERENT SELECTION',k,flush=True)
    if rows:save(D/'paper/supplement/S26_checkpoints.csv',rows)
    if rej:save(D/'paper/supplement/S27_checkpoint_rejections.csv',rej)
    return rows
if __name__=='__main__':
    cp,delta=overlay()
    states=[s for loc in ('grid','split','services') for s in extract(loc)]
    assert len(states)==21
    states.sort(key=lambda s: (s[-1]['planned'],s[-1]['C']==1))
    for j,state in enumerate(states):
        for gate,d in ([('L',0),('P',0),('L',1),('P',1)] if j%2==0 else [('P',1),('L',1),('P',0),('L',0)]):
            run(state,gate,d)
            combine()
    assert len(combine())==84
    print('Completed 21 checkpoints',flush=True)

