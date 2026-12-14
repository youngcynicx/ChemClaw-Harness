"""Secondary Stöber protocol projection. Load v0.4.1 in a fresh process, never mix module namespaces."""
from pathlib import Path
import sys,os,json,hashlib,time,copy
S=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(S/'model41/source'))
from chemclaw_v032.runtime import compile_campaign,write_json
from chemclaw_v032.planning import ready_group,plan_group
from chemclaw_v032.motion import MotionBackend,MotionRejected,SkillBuilder,pump_offset
from chemclaw_v032.protocol import Rejected
from chemclaw_v032.world import project_step,total
from roots import AuditSequence,digest
import chemclaw_v032,mujoco,numpy
assert 'model41' in chemclaw_v032.__file__
home=S/'raw/transfer'
home.mkdir(exist_ok=True)
def run(loc,gate):
    os.environ['CHEM_PREFIX']=gate
    f=home/f'{loc}-{gate}.json'
    if f.exists():return
    print('Start',loc,gate,time.strftime('%T'),flush=True)
    plan,layout,w=compile_campaign(dict(protocol_id='stober_screen_v1',layout_id=loc,strategy='B1',motion_policy='home'))
    assert plan['protocol_id']=='stober_screen_v1' and w['motion_policy']=='home'
    backend=MotionBackend(loc)
    obj=dict(loc=loc,gate=gate,layout_hash=digest(layout),compiled_hash=digest(plan),scene=backend.scene_sha256,executes=False,
             numpy=numpy.__version__,mujoco=mujoco.__version__,overlay=hashlib.sha256((S/'code/port41.diff').read_bytes()).hexdigest(),
             results=[],registry=layout.get('registry',layout.get('module_registry')))
    try:
        backend.workspace.compile(w)
        if not all(rack['passed'] for rack in backend.workspace.racks().values()):raise Rejected('rack_incompatible')
        raw=SkillBuilder(backend,w,w).frames[0]
        for k in ('qpos','mocap_pos','mocap_quat'):raw[k]=raw[k].tolist()
        initial=backend.auditor.evaluate((raw,))
        if initial['status']!='passed':raise Rejected('initial_rejected',audit=initial)
    except (Rejected,MotionRejected) as ex:
        obj.update(initial=ex.reason,details=ex.details)
        write_json(f,obj);print(loc,gate,ex.reason,flush=True);return
    obj.update(initial='passed')
    for entity in (*w['modules'].values(),*w['vials'].values()):
        if entity['position_evidence']=='planned':entity['position_evidence']='observed_sim'
    w.update(physical_state='verified',scene_sha256=backend.scene_sha256,status='planning')
    plan['devices']['planning'].update(max_preflights_per_group=1080,max_layout_candidates=16)
    call=backend.generate
    def tracked(step,before,after,**kwargs):
        assert not kwargs.get('continuous',False)
        attempted.append(step['id'])
        return call(step,before,after,**kwargs)
    backend.generate=tracked
    with AuditSequence(backend,1,backend.scene_sha256,home/'cache') as audits:
        for i in range(2):
            g,wake=ready_group(plan,w,allow_early_preflight=True)
            assert g and not wake
            pre=total(w)
            rec=dict(group=g['id'],members=g.get('sample_ids',[]),state=digest(w),audits=[],rejects=[],success=False)
            obj['results'].append(rec)
            attempts=rec['rejects'];attempted=[];audits.records=rec['audits']
            def capture(phase,record):
                if phase=='rejected':
                    assert record['preflights']==len(attempted)
                    attempts.append({k:v for k,v in record.items() if k!='details'})
            t=time.monotonic()
            try:
                route,decision=plan_group(w,g,plan,layout,backend,MotionRejected,audits=audits,progress=capture)
            except Rejected as exc:
                assert exc.reason in {'budget_exhausted','no_complete_skill_chain_within_candidate_model','no_geometric_layout_within_move_budget'},exc.reason
                assert len(attempted)==exc.details['preflights']
                rec.update(reason=exc.reason,G=len(attempted),C=exc.details['candidates'],elapsed=time.monotonic()-t)
                print(loc,gate,g['id'],len(attempted),rec['C'],exc.reason,flush=True)
                break
            assert decision['preflights']==len(attempted)
            accepted=[]
            for a in route:
                assert a.motion is not None and a.motion.audit['status']=='passed'
                dur=a.motion.frames[-1]['t_s']
                w=project_step(w,a.step,plan,layout,duration_s=dur,pump_offset_s=pump_offset(a.step,a.motion.frames))
                w['motion_checkpoint']=backend.checkpoint(a.motion)
                accepted.append([a.step['id'],a.motion.audit['dense_preflight_sha256'],dur])
            assert total(w)==pre
            rec.update(success=True,G=len(attempted),C=decision['candidates'],reason='planned',accepted=accepted,hash=digest(accepted),
                       elapsed=time.monotonic()-t,selected=decision['layout'])
            print(loc,gate,g['id'],len(attempted),rec['C'],len(accepted),rec['hash'][:10],time.strftime('%T'),flush=True)
    write_json(f,obj)
if __name__=='__main__':
    for i,loc in enumerate(['stober_v041','stober_v041_rear','stober_v041_swap','shared_v041']):
        for g in ('LP' if i%2 else 'PL'):run(loc,g)
