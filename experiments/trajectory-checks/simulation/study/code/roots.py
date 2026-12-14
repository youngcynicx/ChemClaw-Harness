"""Motion planning experiments only. No runtime commands or hardware access.
Each case projects all working-liquid descendants under one cumulative budget.
Each independent skill audit is evaluated in sequence or retrieved by exact identity.
"""
import sys,os,hashlib,json,time,traceback,collections,copy,gc
from pathlib import Path
from dataclasses import replace
from concurrent.futures import ProcessPoolExecutor,as_completed
S=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(S/'model/source'))
from chemclaw_v032.runtime import compile_campaign,write_json
from chemclaw_v032.planning import plan_group
from chemclaw_v032.protocol import Rejected
from chemclaw_v032.scheduling import fallback_schedule
from chemclaw_v032.world import project_step,refresh_progress,total
from chemclaw_v032.audit_workers import CandidateAudits
from chemclaw_v032.configs import LAYOUTS
T=S/'raw/roots'
T.mkdir(exist_ok=True,parents=True)
def digest(obj): return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
def note(*args):print(time.strftime('%H:%M:%S'),*args,flush=True)
def trim(d):return {k:v for k,v in d.items() if k not in ('failures','audit','rejected')}
class AuditSequence(CandidateAudits):
    def inspect(self,items,motion_rejected,*,check_control=None):
        from chemclaw_v032.motion import trace_fingerprint
        for index,item in enumerate(items):
            if item.motion is None:continue
            if check_control:check_control()
            start=time.monotonic()
            h=trace_fingerprint(item.motion.frames)
            f,rec=self._cached(h)
            hit=rec is not None
            if not hit:
                rec=dict(self.backend.auditor.evaluate(item.motion.frames),dense_preflight_sha256=h)
                self._remember(f,rec)
            t=time.monotonic()-start
            self.records.append(dict(step=item.step['id'],trace=h,cache=f.stem,hit=hit,actual_s=t,
                                ok=rec['status']=='passed',n=rec['original_samples'],extra=rec['interpolated_samples'],
                                bad=rec['illegal_pairs'][:2],issues=rec['first_issue_indices']))
            if rec['status']!='passed':
                raise motion_rejected("independent trajectory preflight rejected the skill",
                                     {"audit":rec,"step_id":item.step["id"],"kind":"independent_audit"})
            yield index,replace(item.motion,audit=dict(rec,independent_cache_hit=hit))
def case(loc,width,gate,strategy='B1',G=1080,C=16,tag='main',cold=False):
    from chemclaw_v032.motion import MotionBackend,MotionRejected,pump_offset,SkillBuilder
    import numpy,mujoco
    os.environ['CHEM_PREFIX']=gate
    key=f'{tag}-{loc}-{strategy}-{width}-{gate}'
    dest=T/(key+'.json')
    if dest.exists():
        row=json.loads(dest.read_text(encoding='utf8'))
        assert row['key']==key and row['limit']==[G,C] and row['complete']
        return row['success']
    start=time.monotonic()
    plan,layout,world=compile_campaign(dict(layout_id=loc,strategy=strategy))
    for _ in range(3-width):
        plan=fallback_schedule(plan,plan['groups'][0],world)
    refresh_progress(world,plan)
    root=[grp for grp in plan['groups'] if grp.get('batch_root')=='WORK-01']
    assert [x for grp in root for x in grp['sample_ids']]==['W32','W64','W80']
    backend=MotionBackend(loc)
    raw=SkillBuilder(backend,world,world).frames[0]
    for k in ('qpos','mocap_pos','mocap_quat'):raw[k]=raw[k].tolist()
    initial=backend.auditor.evaluate((raw,))
    for entity in (*world["modules"].values(), *world["vials"].values()):entity["position_evidence"]="observed_sim"
    world.update(physical_state='verified',scene_sha256=backend.scene_sha256,status='planning')
    row=dict(key=key,loc=loc,width=width,gate=gate,strategy=strategy,limit=[G,C],scene=backend.scene_sha256,
             layout_hash=digest(layout),plan_hash=digest(plan),initial=initial['status'],initial_issues=initial['illegal_pairs'][:4],
             overlay=hashlib.sha256((S/'code/overlay.diff').read_bytes()).hexdigest(),numpy=numpy.__version__,mujoco=mujoco.__version__,
             python=sys.version,groups=[],success=False,complete=False,cold=cold,execution=False)
    if row['initial']!='passed':
        row.update(reason='initial_rejected',G=0,C=0,complete=True,elapsed=time.monotonic()-start)
        write_json(dest,row);return False
    generated=[]; gen=backend.generate
    def tracked(step,before,after):
        t=time.monotonic()
        rec={'step':step['id'],'kind':step['kind']}
        generated.append(rec)
        try:
            motion=gen(step,before,after)
            rec['frames']=len(motion.frames)
            return motion
        finally:rec['s']=time.monotonic()-t
    backend.generate=tracked
    gsum=csum=0
    prefix=[]
    cache=(S/'raw/cold'/key if cold else S/'raw/receipts')
    before_total=total(world)
    with AuditSequence(backend,1,backend.scene_sha256,cache) as audits:
        for grp in root:
            remaining=G-gsum;tries=C-csum
            if min(remaining,tries)<=0: row['reason']='root_budget_exhausted';break
            plan['devices']['planning'].update(max_preflights_per_group=remaining,max_layout_candidates=tries)
            trace=dict(group=grp['id'],members=grp['sample_ids'],candidates=[],audits=[],generation=[],success=False)
            row['groups'].append(trace)
            audits.records=trace['audits'];generated=trace['generation']
            def progress(phase,rec):
                if phase!='rejected':return
                data={k:v for k,v in rec.items() if k!='details'}
                data.update(audit_at=len(audits.records),detail=trim(rec.get('details',{})))
                assert data['preflights']==len(generated)
                trace['candidates'].append(data)
            try:
                route,decision=plan_group(world,grp,plan,layout,backend,MotionRejected,audits=audits,progress=progress)
            except Rejected as err:
                assert err.reason in {'budget_exhausted','no_complete_skill_chain_within_candidate_model','no_geometric_layout_within_move_budget'},err.reason
                assert len(generated)==err.details.get('preflights',0)
                gsum+=len(generated);csum+=err.details.get('candidates',0)
                trace.update(failure=err.reason,details=trim(err.details))
                row['reason']=err.reason
                break
            assert decision['preflights']==len(generated)
            assert len(trace['candidates'])+1==decision['candidates']
            gsum+=len(generated);csum+=decision['candidates']
            accepted=[]
            for item in route:
                assert item.motion and item.motion.audit['status']=='passed'
                duration=item.motion.frames[-1]['t_s']
                off=pump_offset(item.step,item.motion.frames)
                world=project_step(world,item.step,plan,layout,duration_s=duration,pump_offset_s=off)
                world['motion_checkpoint']=backend.checkpoint(item.motion)
                accepted.append([item.step['id'],item.motion.audit['dense_preflight_sha256'],duration])
            prefix+=accepted
            assert before_total==total(world)
            assert all(world['samples'][x]['process_state']=='prepared_sim' for x in grp['sample_ids'])
            trace.update(success=True,accepted=accepted,decision=decision)
        else:
            assert world['progress']['work_completed']==3 and 'WORK-01-done' in world['done']
            assert all(world['vials']['V-'+x]['liquid']['volume_uL']==3000 for x in ('W32','W64','W80'))
            row.update(success=True,reason='planned')
    assert gsum<=G and csum<=C
    row.update(G=gsum,C=csum,prefix_steps=len(prefix),prefix_hash=digest(prefix),elapsed=time.monotonic()-start,
               prefix_duration_s=world['sim_time_s'],work_done=world['progress']['work_completed'],complete=True)
    write_json(dest,row)
    note(key,'plan' if row['success'] else row['reason'],gsum,csum,'steps',len(prefix),'wall',round(row['elapsed'],1))
    return row['success']
def cluster(job):
    loc,w,gates,tag=job
    for gate in gates:
        case(loc,w,gate,tag=tag)
        gc.collect()
    return job
def queue(phase):
    bases=['split','grid','services']
    stress=[k for k in LAYOUTS if k.startswith('shift')]
    other=[k for k in LAYOUTS if k.startswith('perm') and k.endswith('1')]
    rest=[k for k in LAYOUTS if k.startswith('perm') and not k.endswith('1')]
    assert [len(a) for a in (bases,stress,other,rest)]==[3,8,5,18]
    if phase=='primary':todo=[(l,3) for l in bases+stress+other+rest]
    elif phase=='width':todo=[(l,w) for w in (1,2) for l in bases+other]
    elif phase=='expand':todo=[(l,w) for w in (1,2) for l in stress+rest]
    else:raise ValueError(phase)
    return [(l,w,'PL' if idx%2==0 else 'LP','main') for idx,(l,w) in enumerate(todo)]
if __name__=='__main__':
    if sys.argv[1]=='single':
        case(sys.argv[2],int(sys.argv[3]),sys.argv[4],sys.argv[5],int(sys.argv[6]),int(sys.argv[7]),sys.argv[8])
    else:
        jobs=[t for stage in sys.argv[2:] for t in queue(stage)]
        note(len(jobs),'group pairs,',sys.argv[1],'processes')
        with ProcessPoolExecutor(max_workers=int(sys.argv[1])) as pool:
            futures=[pool.submit(cluster,j) for j in jobs]
            failures=[]
            for f in as_completed(futures):
                try:f.result()
                except Exception as e:
                    traceback.print_exc()
                    failures.append(str(e))
                    if len(failures)>=3:
                        for j in futures:j.cancel()
                        break
        if failures:raise RuntimeError(failures)
