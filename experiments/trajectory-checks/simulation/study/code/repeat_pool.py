"""Three-worker runs initialized with exactly the consumed receipts from matching S25 searches.
The timed code matches resources.py. Copies and integrity checks occur outside the timer.
"""
import os,sys,time,json,hashlib,gc,collections,datetime,shutil
from roots import S,T,compile_campaign,plan_group,project_step,CandidateAudits,digest,write_json,refresh_progress
from chemclaw_v032.motion import MotionBackend,MotionRejected,SkillBuilder,trace_fingerprint
from anchors import read,save,sha
cold=S/'raw/resources'
out=S/'raw/repeated'
out.mkdir(exist_ok=True)
orders=('LPER','PRLE','REPL','ELRP')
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
    comp=read(T/(('main' if gate in 'LP' else 'alt')+f'-split-B1-3-{gate}.json'))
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
    futures=[];offered=[];rejections=[]
    def capture(phase,record):
        if phase=='rejected':rejections.append(record)
    coldrow=read(cold/(key+'.json'))
    assert coldrow['complete']==1 and coldrow['initial_cache']==0 and coldrow['gate']==gate
    src,=[q for q in cold.glob(key+'-*') if q.is_dir() and len(list(q.glob('*.json')))==coldrow['distinct_consumed']]
    def inventory(path):
        return {p.stem:sha(p.read_bytes()) for p in sorted(path.glob('*.json'))}
    known=inventory(src)
    assert set(known)=={a['cache'] for g in comp['groups'] for a in g['audits']}
    log.mkdir()
    for receipt in known:shutil.copyfile(src/(receipt+'.json'),log/(receipt+'.json'))
    assert inventory(log)==known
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
    # Every consumed receipt was present. Any completed futures were unused.
    assert inventory(log)==known and inventory(src)==known
    saved=list(log.glob('*.json'))
    logical=sum(len(g['audits']) for g in comp['groups'])
    records=[read(p) for p in saved]
    unique={a['trace'] for g in comp['groups'] for a in g['audits']}
    assert len(unique)==len(records) and {v['dense_preflight_sha256'] for v in records}==unique
    assert n+hits==len(offered)
    poses=lambda rows:sum(v['original_samples']+v['interpolated_samples'] for v in rows)
    assert hits>=logical and {a['dense_preflight_sha256'] for a in done}.isdisjoint(unique)
    assert len(rejections)==coldrow['rejections']
    assert decision['candidates']==coldrow['C'] and decision['preflights']==coldrow['G']
    assert all(item.motion.audit['independent_cache_hit'] for item in route)
    assert len(offered)==coldrow['offered']
    result=dict(block=r,position=pos,gate=gate,start=stamp,workers=3,initial_cache=len(known),
                G=comp['G'],C=comp['C'],logical_checks=logical,logical_hits=logical,offered=len(offered),
                offered_hits=hits,submitted=n,cancelled=n-j,computed=j,distinct_consumed=len(saved),
                speculative=j,poses_computed=poses(done),poses_consumed_unique=poses(records),
                planning_s=solved-start,shutdown_s=ended-solved,total_s=ended-start,prefix_sha256=digest(prefix),
                rejections=len(rejections),receipt_inventory_sha256=digest(known),complete=1)
    write_json(dest,result)
    print(key,'G',result['G'],'offered',len(offered),'evaluated',j,'unused',j,
          'time',round(solved-start,2),round(ended-start,2),flush=True)
def combine():
    rows=[read(p) for p in sorted(out.glob('block*.json'))]
    if rows: save(S.parent/'paper/supplement/S73_repeated_searches.csv',rows)
    return rows
if __name__=='__main__':
    for r,order in enumerate(orders,1):
        if len(sys.argv)>1 and r not in [int(n) for n in sys.argv[1:]]:continue
        for pos,gate in enumerate(order,1):
            main(r,pos,gate)
            combine()
            gc.collect()
    allrows=combine()
    if len(sys.argv)==1: assert len(allrows)==16


