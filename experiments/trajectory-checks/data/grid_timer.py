"""Optional Grid timing experiment. Requires the local v0.3.2 study with integrated
L0 and P0 records. No motion is applied. Not part of the numerical check.
Read grid_wait.py to inspect the recorded measurements without a robot model.
From an isolated project root after the 'integrated' stage, for example:
  python -B paper/supplement/grid_timer.py --out new_timing
  python -B paper/supplement/grid_timer.py --out new_timing --pairs 1 2 3 4 5 6 7 8 9 10
  python -B paper/supplement/grid_timer.py --out new_timing --combine
Outputs are written in a new directory. Combination refuses an incomplete pair.
"""
from pathlib import Path
import os,time,csv,json,sys,hashlib,gc,datetime,importlib.util,argparse,shutil
HERE=Path(__file__).resolve().parent
D=HERE.parents[1];S=D/'study'
sys.path.insert(0,str(S/'code'))
from roots import digest,compile_campaign,fallback_schedule,CandidateAudits
from chemclaw_v032.store import replay
from chemclaw_v032.motion import MotionBackend,MotionRejected
from chemclaw_v032.protocol import Rejected
from budget import read
if not __debug__:raise RuntimeError('Enable assertions.')
spec=importlib.util.spec_from_file_location('chemclaw_v032.checkpoint_planning',S/'derived/checkpoint_planning.py')
cp=importlib.util.module_from_spec(spec);sys.modules[spec.name]=cp;spec.loader.exec_module(cp)
def inputs():
    paths=read(34);searches=read(37)
    states={}
    for k in 'LP':
        case='grid-B2-'+k+'0'
        records=[t for t in searches if t['case']==case and t['batch_root']=='CHAR-03']
        assert len(records)==(3 if k=='L' else 1)
        loc=S/'raw/integrated'/case/'runs'/records[0]['run_id']
        ev=[json.loads(x) for x in (loc/'events.jsonl').open(encoding='utf8')]
        plan,layout,_=compile_campaign(dict(layout_id='grid',strategy='B2'))
        plan['devices']['planning']['audit_workers']=1
        assert json.loads((loc/'layout.json').read_bytes())==layout
        states[k]=[]
        for i,z in enumerate(records):
            if i==1:plan=fallback_schedule(plan,g,w)
            n=int(z['event']);w=replay(ev[:n])
            g=next(t for t in plan['groups'] if t['id']==z['group'])
            assert digest([w,plan])==z['inputs'] and len(w['done'])==int(z['committed'])
            assert ev[n]['kind']=='layout.planning' and ev[n]['group_id']==g['id']
            assert plan['devices']['planning']['max_preflights_per_group']==360
            assert plan['devices']['planning']['max_layout_candidates']==16
            end=int(records[i+1]['event']) if i+1<len(records) else len(ev)
            expected=[[v['step'],v['preflight_sha256'],float(v['duration_s'])] for v in paths
                      if v['case']==case and n<int(v['seq'])<=end]
            assert bool(expected)==bool(int(z['selected']))
            rejects=[[v['candidate'][a] for a in ('candidate','step_id','preflights','reason')]
                     for v in ev[n:end] if v['kind']=='layout.candidate_rejected']
            states[k].append((z,w,g,plan,layout,expected,rejects))
        assert plan==json.loads((loc/'protocol.json').read_bytes())
    a,b=states['L'][0],states['P'][0]
    assert a[2:5]==b[2:5]
    def reduced(w):
        w=json.loads(json.dumps(w))
        for key in ('run_id','last_event_seq','presentation_frame','presentation_time_s','started_wall_utc'):w.pop(key,None)
        for t in w['samples'].values():t.pop('last_event_seq',None)
        return w
    assert reduced(a[1])==reduced(b[1])
    states['P'][0]=(b[0],*a[1:5],*b[5:])
    assert sum(len(t[5]) for t in states['L'])==49 and len(b[5])==45
    return states

def stamp():return datetime.datetime.now().astimezone().isoformat(timespec='milliseconds')
def measure(one,k,j,pos,cache,folder):
    ref,before,g,plan,layout,expected,rej=one
    key=f"{j}_{k}_{g['id']}"
    common=digest([before,plan])
    model=MotionBackend('grid')
    assert model.scene_sha256==before['scene_sha256']
    os.environ['CHEM_PREFIX']=k;os.environ['CHEM_DISTANCE']='0'
    offered=[];used=[];missing=[];rejections=[];evaluated=[]
    receipt=[]
    def progress(phase,r):
        if phase=='rejected':rejections.append([r[z] for z in ('candidate','step_id','preflights','reason')])
    def tap(h):
        path,rec=orig_lookup(h)
        offered.append([h,int(rec is not None),path.name])
        return path,rec
    def evaluate(m):
        try:
            v=orig_validate(m)
        except MotionRejected as e:
            evaluated.append('failed')
            raise
        evaluated.append('passed')
        return v
    def inspect(items,*args,**kwargs):
        anchor=len(offered);ids=[q.step['id'] for q in items if q.motion is not None];count=0
        try:
            for idx,m in orig_inspect(items,*args,**kwargs):
                h,hit,name=offered[anchor+count]
                assert h==m.audit['dense_preflight_sha256'] and ids[count]==items[idx].step['id']
                assert m.audit['status']=='passed'
                used.append([ids[count],h,'passed',hit,name])
                count+=1
                yield idx,m
        except MotionRejected as err:
            h,hit,name=offered[anchor+count];a=err.details['audit']
            assert a['status']=='failed' and ids[count]==err.details['step_id']
            used.append([ids[count],h,'failed',hit,name])
            # Native serial evaluation raises before storing a failing result.
            # Keep the record for subsequent warm visits, outside the timed search.
            if not hit:missing.append((name,dict(a,dense_preflight_sha256=h,namespace=checks.cache_namespace)))
            raise
    with CandidateAudits(model,1,model.scene_sha256,cache) as checks:
        assert checks.pool is None
        orig_lookup=checks._cached;checks._cached=tap
        orig_inspect=checks.inspect;checks.inspect=inspect
        orig_validate=model.validate;model.validate=evaluate
        print(stamp(),'enter',key,flush=True);began=stamp()
        p1=time.process_time_ns();w1=time.perf_counter_ns()
        try:
            route,r=cp.plan_group(before,g,plan,layout,model,MotionRejected,audits=checks,progress=progress)
        except Rejected as e:
            w2=time.perf_counter_ns();p2=time.process_time_ns()
            result=e.reason;r=e.details;route=[]
        else:
            w2=time.perf_counter_ns();p2=time.process_time_ns()
            result='selected'
        ended=stamp()
    got=[[q.step['id'],q.motion.audit['dense_preflight_sha256'],q.motion.frames[-1]['t_s']]
         for q in route if q.motion is not None]
    metrics=dict(pair=j,cache='empty' if j in (1,6) else ('primed' if j<7 else 'passes'),order=order[j],position=pos,case=ref['case'],
                 group=g['id'],source_event=ref['event'],inputs=common,reference_inputs=ref['inputs'],result=result,
                 G=r['preflights'],C=r['candidates'],A=len(used),lookups=len(offered),lookup_hits=sum(x[1] for x in offered),
                 reused=sum(x[3] for x in used),computed=len(evaluated),n_rejected=len(rejections),
                 paths=len(got),selected_sha256=digest(got),checks_sha256=digest([e[:3] for e in used]),
                 rejected_sha256=digest(rejections),start=began,end=ended,elapsed_ns=w2-w1,cpu_ns=p2-p1)
    log=folder/(key+'.json')
    log.write_text(json.dumps(dict(row=metrics,trajectory=got,checks=used,computed=evaluated,offered=offered,
                                   rejected=rejections,seed_failures=missing),ensure_ascii=False,allow_nan=False),encoding='utf8')
    print(stamp(),'exit',key,result,r['preflights'],r['candidates'],len(rejections),len(got),
          'checks',len(used),'fresh',len(evaluated),'wall',round((w2-w1)/1e9,3),flush=True)
    assert digest([before,plan])==common and result==ref['outcome']
    assert str(r['preflights'])==ref['G'] and str(r['candidates'])==ref['C']
    assert got==expected and rejections==rej and len(offered)==int(ref['lookups'])
    assert [a[2] for a in used if not a[3]]==evaluated
    if metrics['cache']=='primed':assert len(evaluated)==0
    return metrics
order={1:'LP',2:'PL',3:'LP',4:'LP',5:'PL',6:'PL',7:'PL',8:'LP',9:'LP',10:'PL'}
def pair(j,states,base):
    dest=base/f'pair_{j}';dest.mkdir(exist_ok=False)
    items=[]
    for pos,k in enumerate(order[j],1):
        cache=dest/('cache_'+k)
        if j in (1,6):cache.mkdir()
        else:
            parent=base/'pair_1'
            assert (parent/'checked.json').is_file()
            shutil.copytree(parent/('cache_'+k),cache)
            files=[t for t in cache.rglob('*.json')]
            assert files and all(json.loads(t.read_bytes())['status']=='passed' for t in files)
            assert len(files)==(49 if k=='L' else 51)
            # Pairs 7-10 use only the directory the serial evaluator left.
            # Pairs 2-5 also prefill the verdicts raised as exceptions.
            for src in (parent.glob('1_'+k+'_*.json') if j<7 else []):
                for name,r in json.loads(src.read_bytes())['seed_failures']:
                    p=cache/name
                    if p.exists():
                        old=json.loads(p.read_bytes())
                        assert all(r[u]==old[u] for u in ('status','dense_preflight_sha256','namespace'))
                    else:p.write_text(json.dumps(r,allow_nan=False),encoding='utf8')
        for one in states[k]:
            gc.collect()
            items.append(measure(one,k,j,pos,cache,dest))
    assert len(items)==4
    (dest/'checked.json').write_text(json.dumps(items,indent=2),encoding='utf8')
    print('Pair complete',j,flush=True)
def combine(base):
    rows=[]
    for j in order:
        sub=base/f'pair_{j}'
        if not sub.exists():continue
        u=json.loads((sub/'checked.json').read_bytes())
        assert len(u)==4
        rows+=u
    assert {v['pair'] for v in rows} ==set(order)
    target=base/'S100_final_search_times.csv'
    with target.open('x',encoding='utf8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=rows[0]);w.writeheader();w.writerows(rows)
    print('Measurement rows',len(rows),target)
if __name__=='__main__':
    a=argparse.ArgumentParser(description=__doc__)
    a.add_argument('--out',type=Path,required=True)
    a.add_argument('--pairs',type=int,nargs='+',choices=order)
    a.add_argument('--combine',action='store_true')
    args=a.parse_args()
    base=args.out.resolve()
    if args.combine:combine(base)
    else:
        f=inputs();print('Verified restored entries, planned program and all reference rows',flush=True)
        base.mkdir(exist_ok=True)
        for j in args.pairs or []:pair(j,f,base)

