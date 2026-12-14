"""Measure the specified pair for the first opening in every individually passing Split proposal."""
from pathlib import Path
import numpy as np
import sys, math, json
from roots import S,compile_campaign,project_step,digest
from anchors import read,save,table
from chemclaw_v032.planning import geometry_candidates,required_modules
from chemclaw_v032.motion import MotionBackend,pump_offset,trace_fingerprint
from chemclaw_v032.audit import TrajectoryAuditor,Density
base=S/'raw/order'
folder=S/'raw/menu_gap';folder.mkdir(exist_ok=True)
out=S.parent/'paper/supplement'
plan,l,w=compile_campaign(dict(layout_id='split',strategy='B1'))
for m in (*w['modules'].values(),*w['vials'].values()):m['position_evidence']='observed_sim'
group=plan['groups'][0];ops=[st for st in plan['steps'] if st['id'] in group['step_ids']]
assert ops[0]['id']=='WORK-01-01-open_vial'
menu=list(geometry_candidates(l,w,required_modules(w,ops),4));assert len(menu)==44
builder=MotionBackend('split')
ref={(r['candidate'],r['density_factor']):r for r in table(out/'S11_density.csv')}
def calculate(j,reference):
    choice=menu[j-1];world=w
    operations=[dict(id='WORK-01-layout-r0-'+str(i+1),group_id=group['id'],kind='relocate_module',
               module_id=module,dock_id=dock,phase=group['phase'],depends_on=[]) for i,(module,dock) in enumerate(choice.relocations)]
    for step,original in zip(operations+[ops[0]],reference):
        motion=builder.generate(step,world,project_step(world,step,plan,l))
        fingerprint=trace_fingerprint(motion.frames)
        assert fingerprint==original[1] and step['id']==original[0] and motion.frames[-1]['t_s']==original[2]
        world=project_step(world,step,plan,l,duration_s=motion.frames[-1]['t_s'],pump_offset_s=pump_offset(step,motion.frames))
        world['motion_checkpoint']=builder.checkpoint(motion)
    assert step['id']==ops[0]['id']
    for mult in [1,2]:
        f=folder/f'C{j:02d}-{mult}.json'
        if f.is_file():
            value=read(f)
            assert value['summary']['trace']==fingerprint and value['summary']['density_factor']==mult
            yield value
            continue
        auditor=TrajectoryAuditor(builder.scene)
        i,k=[auditor.model.geom(s).id for s in ('V-W32__body','CAP-W64__shell')]
        radii=[auditor.model.geom_size[u,0]*1000 for u in (i,k)]
        sizes=[auditor.model.geom_size[u,1]*1000 for u in (i,k)]
        values=[];points=[]
        standard=auditor.sample
        def sample(state,index,u,result):
            a,b=[auditor.data.geom_xpos[z].copy()*1000 for z in (i,k)]
            ax,n=[auditor.data.geom_xmat[z].reshape(3,3)[:,2].copy() for z in (i,k)]
            scalar=abs(n.dot(ax))
            if scalar>=1-1e-13:
                v=a-b
                z=float(n.dot(v));r=float(np.linalg.norm(v-z*n))-sum(radii);zz=abs(z)-sum(sizes)
                gap=math.hypot(max(0,r),max(0,zz)) if max(r,zz)>0 else max(r,zz)
                values.append((gap,state.t,state.phase))
                row=dict(candidate=j,density_factor=mult,ordinal=len(values),axial_cosine=scalar,
                         radius_a_mm=radii[0],radius_b_mm=radii[1],half_a_mm=sizes[0],half_b_mm=sizes[1])
                for obj,value in [('a',a),('b',b),('axis',n)]:
                    row.update({obj+'_'+name:float(v) for name,v in zip('xyz',value)})
                row.update(frame=index,fraction=u,t_s=state.t,phase=state.phase)
                points.append(row)
            standard(state,index,u,result)
        auditor.sample=sample
        rec=auditor.evaluate(motion.frames,density=Density(.375/mult,.125/mult,.5/mult))
        if mult==1:assert rec['status']=='passed'
        gap,t,phase=min(values) if values else (None,None,'')
        if j==13:
            match=ref[str(j),str(mult)]
            assert abs(gap-float(match['pair_gap_mm']))<1e-8 and int(match['parallel_samples'])==len(values)
        summary=dict(candidate=j,density_factor=mult,dock_M03=choice.dock_by_module['M03'],trace=fingerprint,
            accepted_chain=digest(reference),first_16=int(j<=16),step=ops[0]['id'],duration_s=motion.frames[-1]['t_s'],
            total_motion_s=sum(v[2] for v in reference),status=rec['status'],illegal_pairs=len(rec['illegal_pairs']),
            unresolved=len(rec['unresolved_pairs']),base=rec['original_samples'],extra=rec['interpolated_samples'],
            parallel_samples=len(values),minimum_signed_mm=gap,minimum_s=t,phase=phase,
            at_least_0p1_mm=int(gap>=.1) if values else '')
        value=dict(summary=summary,points=points,report=rec)
        f.write_text(json.dumps(value,sort_keys=True),encoding='utf8')
        print(j,mult,summary['dock_M03'],rec['status'],gap,len(values),flush=True)
        yield value
if __name__=='__main__':
    done=[];summ=[];pts=[]
    for j in range(1,45):
        pair=[base/f'item{j:02d}-split-B1-3-{g}.json' for g in 'LP']
        if not all(f.is_file() for f in pair):continue
        L,P=map(read,pair);done.append(j)
        assert L['success']==P['success'] and L['scene']==P['scene']==builder.scene_sha256
        if not L['success']:continue
        refplan=L['groups'][0]['accepted']
        assert refplan==P['groups'][0]['accepted']
        for val in calculate(j,refplan):
            summ.append(val['summary']);pts.extend(val['points'])
    print('Available placements',len(done),'accepted',len(summ)//2,flush=True)
    save(S/'derived/menu_gap_progress.csv',summ)
    if '--partial' not in sys.argv:
        assert len(done)==44
        save(out/'S47_openings.csv',summ)
        save(out/'S48_opening_geometry.csv',pts)

