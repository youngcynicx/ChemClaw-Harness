"""Rebuild opening and relocation witnesses from the original B1 request, then independently audit.
This is offline preflight, not a movement of the rejected candidate."""
from pathlib import Path
import sys,os,json,math,csv,hashlib,sqlite3
import numpy as np
from anchors import save,read,sha,table
S=Path(__file__).resolve().parents[1];D=S.parent
sys.path.insert(0,str(S/'model/source'))
from chemclaw_v032.runtime import compile_campaign
from chemclaw_v032.motion import MotionBackend,pump_offset,trace_fingerprint
from chemclaw_v032.audit import TrajectoryAuditor,Density
from chemclaw_v032.world import project_step
from chemclaw_v032.planning import geometry_candidates,required_modules
backend=MotionBackend('split')
plan,layout,initial=compile_campaign({'layout_id':'split','strategy':'B1'})
for entity in (*initial['modules'].values(),*initial['vials'].values()):entity['position_evidence']='observed_sim'
g=plan['groups'][0]
steps=[s for s in plan['steps'] if s['id'] in g['step_ids']]
needed=required_modules(initial,steps)
p=S/'raw/full/split-B1-P-3-360-16'
with sqlite3.connect((p/'campaign.sqlite3').as_uri()+'?mode=ro',uri=True) as db:
    ev=[json.loads(x[0]) for x in db.execute('SELECT event FROM events WHERE seq < 180 ORDER BY seq')]
rejected={e['candidate']['candidate']:e['candidate'] for e in ev if e['kind']=='layout.candidate_rejected'}
applied=next(e for e in ev if e.get('trajectory') and e['step_id']=='WORK-01-01-open_vial')
assert read(next((p/'runs').iterdir())/'initial-readback.json')['scene_sha256']==backend.scene_sha256
out=S/'derived/gap';out.mkdir(exist_ok=True)
def build(cand,stop):
    before=initial
    moves=[{'id':f"WORK-01-layout-r0-{j+1}",'group_id':g['id'],'kind':'relocate_module','module_id':m,'dock_id':d,'phase':g['phase'],'depends_on':[]} for j,(m,d) in enumerate(cand.relocations)]
    for st in moves+steps:
        app=backend.generate(st,before,project_step(before,st,plan,layout))
        if st['id']==stop:return app
        before=project_step(before,st,plan,layout,duration_s=app.frames[-1]['t_s'],pump_offset_s=pump_offset(st,app.frames))
        before['motion_checkpoint']=backend.checkpoint(app)
    raise ValueError(stop)
witness=[]
def clearance(a):
    i,j=[a.model.geom(s).id for s in ('V-W32__body','CAP-W64__shell')]
    A,B=[a.data.geom_xpos[k].copy() for k in (i,j)]
    axis=a.data.geom_xmat[j].reshape(3,3)[:,2]
    cos=abs(axis.dot(a.data.geom_xmat[i].reshape(3,3)[:,2]))
    if cos<1-1e-13:return None
    v=A-B
    pr=axis.dot(v)
    radial=np.linalg.norm(v-axis*pr)-sum(a.model.geom_size[k,0] for k in (i,j))
    axial=abs(pr)-sum(a.model.geom_size[k,1] for k in (i,j))
    gap=(math.hypot(max(0,radial),max(0,axial)) if max(radial,axial)>0 else max(radial,axial))
    if '--geometry' in sys.argv:
        row=dict(candidate=idx,density_factor=factor,ordinal=len(rows)+1,axial_cosine=cos,
                 radius_a_mm=float(a.model.geom_size[i,0]*1000),radius_b_mm=float(a.model.geom_size[j,0]*1000),
                 half_a_mm=float(a.model.geom_size[i,1]*1000),half_b_mm=float(a.model.geom_size[j,1]*1000))
        for name,values in [('a',A*1000),('b',B*1000),('axis',axis)]:
            row.update({name+'_'+dim:float(val) for dim,val in zip('xyz',values)})
        witness.append(row)
    return [float(v*1000) for v in (radial,axial,gap)]
summ=[];tseries=[]
for idx,c in enumerate(geometry_candidates(layout,initial,needed,4),1):
    if idx>13:break
    if idx not in [1,2,13]:continue
    target=rejected[idx]['step_id'] if idx<13 else applied['step_id']
    app=build(c,target);h=trace_fingerprint(app.frames)
    ref=(rejected[idx]['details']['audit'] if idx<13 else applied['audit'])
    assert ref['dense_preflight_sha256']==h
    print('Exact',idx,target,h,flush=True)
    for factor in [1,2,0.5]:
        name=f'c{idx}-x{factor}';a=TrajectoryAuditor(backend.scene)
        orig=a.sample;rows=[]
        def sample(state,index,u,result):
            if idx!=2:
                gap=clearance(a)
                if gap is not None:
                    if '--geometry' in sys.argv:witness[-1].update(frame=index,fraction=u,t_s=state.t,phase=state.phase)
                    rows.append(dict(candidate=idx,density_factor=factor,step=target,index=index,fraction=u,phase=state.phase,
                                     t_s=state.t,lateral_mm=gap[0],axial_mm=gap[1],gap_mm=gap[2]))
            orig(state,index,u,result)
        a.sample=sample
        d=Density(.375/factor,.125/factor,.5/factor)
        result=a.evaluate(app.frames,density=d)
        (out/(name+'.json')).write_text(json.dumps(result,indent=1),encoding='utf8')
        if factor==1:
            assert result['status']==ref['status'] and result['illegal_pairs']==ref['illegal_pairs']
            assert all(result[k]==ref[k] for k in ('original_samples','interpolated_samples'))
        m=min(rows,key=lambda x:x['gap_mm']) if rows else {}
        if rows:
            if idx==1:assert abs(m['gap_mm']-next(z for z in result['illegal_pairs'] if set(z['pair'])=={'V-W32__body','CAP-W64__shell'})['gap_mm'])<1e-8
            rows.sort(key=lambda x:x['t_s'])
            save(out/(name+'.csv'),rows)
            if factor==1:tseries.extend([x for x in rows if x['gap_mm']<12])
        summary=dict(candidate=idx,step=target,trace_hash=h,density_factor=factor,angular_deg=d.joint_deg,slide_mm=d.jaw_mm,
                        object_mm=d.object_mm,original=result['original_samples'],interpolated=result['interpolated_samples'],
                        status=result['status'],issues=str(result['continuity_or_limit_issues']),illegal_pairs=len(result['illegal_pairs']),
                        penetration_mm=result['max_illegal_penetration_mm'],pair_gap_mm=m.get('gap_mm',''),pair_min_time_s=m.get('t_s',''),
                        parallel_samples=len(rows),phase=m.get('phase',''))
        summ.append(summary)
        print(name,result['status'],result['interpolated_samples'],summary['pair_gap_mm'],summary['issues'][:120],flush=True)
if '--geometry' in sys.argv:
    assert len(witness)==sum(r['parallel_samples'] for r in summ)
    for a,b in zip(summ,table(D/'paper/supplement/S11_density.csv'),strict=True):
        assert all(str(a[k])==b[k] for k in b),(a,b)
    for a,b in zip(tseries,table(D/'paper/supplement/S12_clearance.csv'),strict=True):
        assert all(str(a[k])==b[k] for k in b),(a,b)
    save(D/'paper/supplement/S29_cylinders.csv',witness)
else:
    save(D/'paper/supplement/S11_density.csv',summ)
    save(D/'paper/supplement/S12_clearance.csv',tseries)
print('PASS',len(summ),len(tseries))
