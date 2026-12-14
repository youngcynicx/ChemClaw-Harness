"""Balanced cold three-worker checks with identical generation and ordered verdict sequences.
S uses the fixed boundaries at positions 1, 2 and 3 derived from the original E run.
Fresh receipts at entry. Timing comparison only on the original Split B1 group.
"""
import os,sys,time,json,hashlib,gc,collections,datetime,shutil
from pathlib import Path
S=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(S/'sparse/code'))
from sparse_roots import compile_campaign,plan_group,project_step,CandidateAudits,digest,write_json,refresh_progress
from chemclaw_v032.motion import MotionBackend,MotionRejected,SkillBuilder,trace_fingerprint
from anchors import read,save,sha
T=S/'raw/roots'
out=S/'raw/equal'
out.mkdir(exist_ok=True)
orders=('ES','SE','SE','ES')
def main(r,pos,gate):
    key=f'block{r}-{pos}-{gate}'
    dest=out/(key+'.json')
    if dest.is_file():
        prev=read(dest)
        assert prev['gate']==gate and prev['complete']==1
        return
    # Fresh per-invocation directory even after an interrupted measurement.
    log=out/(key+'-'+str(time.time_ns()))
    assert not log.exists()
    assert gate in ('E','S')
    fixture=T/'alt-split-B1-3-E.json'
    freeze=read(S/'sparse/frozen.json')
    assert freeze['sha256']==sha(fixture.read_bytes()) and freeze['indices']==[1,2,3]
    comp=read(fixture)
    assert comp['G']==91 and comp['C']==13
    seq=[x for g in comp['groups'] for x in g['audits']]
    assert len(seq)==91 and len(set(t['trace'] for t in seq))==77
    expected=[1]*91 if gate=='E' else [1]*28+[63]
    assert sum(expected)==len(seq)

    os.environ['CHEM_PREFIX']=gate
    plan,layout,w=compile_campaign(dict(layout_id='split',strategy='B1'))
    refresh_progress(w,plan)
    assert digest(plan)==comp['plan_hash'] and digest(layout)==comp['layout_hash']
    b=MotionBackend('split')
    initial=SkillBuilder(b,w,w).frames[0]
    for k in ('qpos','mocap_pos','mocap_quat'):initial[k]=initial[k].tolist()
    assert b.auditor.evaluate((initial,))['status']=='passed'
    for ent in (*w['modules'].values(),*w['vials'].values()):ent['position_evidence']='observed_sim'
    w.update(physical_state='verified',scene_sha256=b.scene_sha256,status='planning')
    assert w['scene_sha256']==comp['scene'] and comp['limit']==[1080,16]
    plan['devices']['planning'].update(max_preflights_per_group=1080,max_layout_candidates=16,audit_workers=3)
    futures=[];offered=[];rejections=[];blocks=[];time_in_check=[]
    def capture(phase,record):
        if phase=='rejected':rejections.append(record)
    stamp=datetime.datetime.now().astimezone().isoformat(timespec='seconds')
    print(stamp,'start',key,flush=True)
    start=time.monotonic()
    with CandidateAudits(b,3,b.scene_sha256,log) as audits:
        submit=audits.pool.submit
        def queue(*a,**kw):
            f=submit(*a,**kw);futures.append(f)
            return f
        audits.pool.submit=queue
        original=audits._cached
        def lookup(h):
            path,record=original(h)
            offered.append((h,int(record is not None)))
            return path,record
        audits._cached=lookup
        original_inspect=audits.inspect
        def measure(items,*args,**kw):
            count=sum(x.motion is not None for x in items)
            if not count:
                yield from original_inspect(items,*args,**kw)
                return
            blocks.append(count)
            tick=time.monotonic()
            try:
                yield from original_inspect(items,*args,**kw)
            finally:
                time_in_check.append(time.monotonic()-tick)
        audits.inspect=measure
        route,decision=plan_group(w,plan['groups'][0],plan,layout,b,MotionRejected,audits=audits,progress=capture)
        solved=time.monotonic()
    ended=time.monotonic()
    assert all(h.done() for h in futures)
    prefix=[[a.step['id'],a.motion.audit['dense_preflight_sha256'],a.motion.frames[-1]['t_s']] for a in route]
    assert all(a.motion is not None and a.motion.audit['status']=='passed' for a in route)
    assert digest(prefix)==comp['prefix_hash'] and decision['preflights']==comp['G'] and decision['candidates']==comp['C']
    done=[f.result() for f in futures if not f.cancelled()]
    n=len(futures);j=len(done)
    hits=sum(r[1] for r in offered)
    # All work submitted by the pool is either consumed and cached, or superfluous.
    # No cache entries exist at invocation start. Check for repeats of consumed hits.
    saved=list(log.glob('*.json'))
    logical=sum(len(g['audits']) for g in comp['groups'])
    records=[read(p) for p in saved]
    unique={a['trace'] for g in comp['groups'] for a in g['audits']}
    assert len(unique)==len(records) and {v['dense_preflight_sha256'] for v in records}==unique
    assert n+hits==len(offered)
    poses=lambda rows:sum(v['original_samples']+v['interpolated_samples'] for v in rows)
    assert j>=len(saved) and poses(done)>=poses(records)
    assert [h for h,hit in offered]==[a['trace'] for a in seq]
    assert blocks==expected and len(time_in_check)==len(blocks)
    recs={v['dense_preflight_sha256']:v for v in records}
    verdicts=[]
    for x in seq:
        actual=recs[x['trace']]
        assert (actual['status']=='passed')==x['ok']
        assert actual['original_samples']==x['n'] and actual['interpolated_samples']==x['extra']
        verdicts.append([x['trace'],int(x['ok']),x['n'],x['extra']])
    assert len(rejections)==12
    measured=sum(time_in_check)
    assert 0<measured<solved-start
    result=dict(block=r,position=pos,gate=gate,start=stamp,workers=3,initial_cache=0,
                blocks=len(blocks),block_sizes=' '.join(map(str,blocks)),ordered_verdicts_sha256=digest(verdicts),
                check_region_s=measured,other_s=solved-start-measured,block_times_s=' '.join(map(repr,time_in_check)),
                G=comp['G'],C=comp['C'],logical_checks=logical,logical_hits=logical-len(saved),offered=len(offered),
                offered_hits=hits,submitted=n,cancelled=n-j,computed=j,distinct_consumed=len(saved),
                speculative=j-len(saved),poses_computed=poses(done),poses_consumed_unique=poses(records),
                planning_s=solved-start,shutdown_s=ended-solved,total_s=ended-start,prefix_sha256=digest(prefix),
                rejections=len(rejections),complete=1)
    write_json(dest,result)
    print(key,'G',result['G'],'offered',len(offered),'evaluated',j,'surplus',j-len(saved),
          'time',round(solved-start,2),round(ended-start,2),flush=True)
def combine():
    rows=[read(p) for p in sorted(out.glob('block*.json'))]
    if rows: save(S.parent/'paper/supplement/S74_equal_checks.csv',rows)
    return rows
if __name__=='__main__':
    assert len(list((S/'raw/repeated').glob('block*.json')))==16, 'Run the repeat control first.'
    for r,order in enumerate(orders,1):
        if len(sys.argv)>1 and r not in [int(n) for n in sys.argv[1:]]:continue
        for pos,gate in enumerate(order,1):
            main(r,pos,gate)
            combine()
            gc.collect()
    allrows=combine()
    if len(sys.argv)==1: assert len(allrows)==8


