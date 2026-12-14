"""An additional, single-pair positive separation test. Separate simulator root and cache.
The baseline model is unchanged. The new predicate is evaluated in the parent process.
"""
from pathlib import Path
import math,json,sys,time,hashlib,shutil,gzip
import numpy as np
import mujoco
import roots,full
from anchors import read,save,table,sha
from chemclaw_v032 import audit
from chemclaw_v032.audit_workers import CandidateAudits
from chemclaw_v032.motion import trace_fingerprint
S=roots.S
T=S/'positive_checked'
out=S.parent/'paper/supplement'
key='split-B1-P-3-360-16'
data=T/'observations';data.mkdir(exist_ok=True,parents=True)
root=T/'raw/full'/key
target='WORK-01-01-open_vial'
limit=.10
def coordinates(auditor,ids):
    a,b=ids
    n,m=[auditor.data.geom_xmat[k].reshape(3,3)[:,2].copy() for k in ids]
    delta=(auditor.data.geom_xpos[a]-auditor.data.geom_xpos[b])*1000
    return np.concatenate([delta,n,m])
def measure(scene,frames,serial,density_factor):
    before=time.perf_counter()
    h=trace_fingerprint(frames)
    name=f'{serial:03d}_{density_factor}'
    file=data/(name+'.json')
    if file.is_file() and density_factor>1:
        row=read(file)
        assert row['trace']==h
        return row
    a=audit.TrajectoryAuditor(scene)
    ids=[a.model.geom(s).id for s in ('V-W32__body','CAP-W64__shell')]
    assert all(a.model.geom_type[k]==mujoco.mjtGeom.mjGEOM_CYLINDER for k in ids)
    dims=[a.model.geom_size[k,:2]*1000 for k in ids]
    raw=[];meta=[]
    nominal=a.sample
    def sample(state,index,u,result):
        raw.append(coordinates(a,ids))
        meta.append((index,u,state.t,state.phase))
        nominal(state,index,u,result)
    a.sample=sample
    den=audit.Density(.375/density_factor,.125/density_factor,.50/density_factor)
    rec=a.evaluate(frames,density=den)
    assert len(meta)==len(raw)==rec['original_samples']+rec['interpolated_samples']
    if density_factor==1:assert rec['status']=='passed'
    v,x,y=np.hsplit(np.asarray(raw),3)
    dot=lambda u,t:(u*t).sum(axis=1)
    length=lambda t:np.linalg.norm(t,axis=1)
    assert np.max(abs(length(x)-1))<1e-12 and np.max(abs(length(y)-1))<1e-12
    # Evaluate the cylinder support function in six directions. Skip undefined ones.
    vecs=[v,x,y,v-dot(v,x)[:,None]*x,v-dot(v,y)[:,None]*y,np.cross(x,y)]
    values=[]
    for n in vecs:
        z=length(n)
        feasible=z>1e-8
        q=n/np.where(feasible,z,1.)[:,None]
        separation=np.abs(dot(q,v))
        for u,(r,hgt) in zip([x,y],dims):
            separation-=np.abs(dot(q,u))*hgt+length(np.cross(q,u))*r
        values.append(np.where(feasible,separation,-np.inf))
    bound=np.maximum.reduce(values)
    assert np.all(np.isfinite(bound))
    j=int(np.argmin(bound))
    rows=[]
    for pos,(metadata,z) in enumerate(zip(meta,raw),1):
        at,frac,t,phase=metadata
        item=dict(test=serial,density_factor=density_factor,ordinal=pos,frame=at,fraction=frac,t_s=t,phase=phase)
        item.update({k:v for k,v in zip(('dx_mm','dy_mm','dz_mm','ax','ay','az','bx','by','bz'),z)})
        rows.append(item)
    save(data/(name+'.csv'),rows)
    summary=dict(test=serial,density_factor=density_factor,trace=h,nominal_status=rec['status'],radius_A_mm=dims[0][0],
         half_A_mm=dims[0][1],radius_B_mm=dims[1][0],half_B_mm=dims[1][1],base=rec['original_samples'],
         extra=rec['interpolated_samples'],minimum_bound_mm=float(bound[j]),time_s=meta[j][2],phase=meta[j][3],
         at_least_0p1=int(bound[j]>=limit),below_0p1=int(np.sum(bound<limit)),additional_seconds=time.perf_counter()-before,
         evaluator=sha(Path(audit.__file__).read_bytes()),additional_source=sha(Path(__file__).read_bytes()))
    file.write_text(json.dumps(summary,sort_keys=True),encoding='utf8')
    if density_factor==1:
        stored=json.dumps(list(frames),sort_keys=True,separators=(',',':'),allow_nan=False,
                          default=lambda x:x.tolist() if isinstance(x,np.ndarray) else x.item()).encode()
        assert trace_fingerprint(json.loads(stored))==h
        (data/(name+'.json.gz')).write_bytes(gzip.compress(stored))
    print('Opening test',serial,density_factor,h[:12],summary['nominal_status'],summary['minimum_bound_mm'],summary['at_least_0p1'],flush=True)
    return summary
def trial():
    if (root/'validation.json').is_file():
        print('Already complete.')
        return
    assert not (root/'settings.json').exists(),'Use a fresh copy for a new request.'
    (T/'code').mkdir(exist_ok=True)
    shutil.copy2(S/'code/overlay.diff',T/'code/overlay.diff')
    (T/'spec.json').write_text(json.dumps(dict(proposal='Split, B1, P, original order',predicate='positive support gap in sampled W32 body / W64 cap',
        threshold_mm=limit,code_sha256=sha(Path(__file__).read_bytes()),workers=3)),encoding='utf8')
    original=CandidateAudits.inspect;seen=[]
    def guard(self,items,motion_rejected,*,check_control=None):
        for j,motion in original(self,items,motion_rejected,check_control=check_control):
            if items[j].step['id']==target:
                row=measure(self.backend.scene,motion.frames,len(seen)+1,1)
                seen.append(row)
                if not row['at_least_0p1']:
                    raise motion_rejected("Additional projected separation below 0.10 mm",
                         {'step_id':target,'kind':'extra_positive_separation','bound_mm':row['minimum_bound_mm'],'trace':row['trace']})
            yield j,motion
    CandidateAudits.inspect=guard
    full.S=T
    full.run(key,3)
    assert seen
def dense():
    assert (root/'validation.json').is_file()
    b=roots.compile_campaign(dict(layout_id='split',strategy='B1'))
    from chemclaw_v032.scene import Workcell
    scene=Workcell('split')
    for m in sorted(data.glob('*_1.json.gz')):
        raw=json.loads(gzip.decompress(m.read_bytes()))
        serial=int(m.name[:3])
        assert read(data/f'{serial:03d}_1.json')['trace']==trace_fingerprint(raw)
        measure(scene,raw,serial,2)
def post():
    assert (root/'validation.json').is_file()
    import full_post
    full_post.S=T;full_post.index=T/'derived/full';full_post.index.mkdir(exist_ok=True,parents=True)
    r=full_post.inspect(key)
    v=read(root/'validation.json')
    p=root/'runs'/v['run_id']
    ev=[json.loads(l) for l in (p/'events.jsonl').open(encoding='utf8')]
    measured=[read(q) for q in sorted(data.glob('*_1.json'))]
    tried=[e['candidate'] for e in ev if e['kind']=='layout.candidate_rejected' and e['candidate']['reason'].startswith('Additional projected')]
    item=[e for e in ev if e['kind']=='layout.selected' and e['group_id']=='WORK-01']
    assert len(tried)+len(item)==len(measured)
    links={}
    for t in tried:links[t['details']['trace']]=t['candidate']
    if item:
        fn=next(q for q in r['paths'] if q['step']==target)['preflight_sha256']
        assert measured[-1]['trace']==fn and measured[-1]['at_least_0p1']==1
        links[fn]=item[0]['decision']['candidates']
    rows=[read(q) for q in sorted(data.glob('*_?.json'))]
    assert len(rows)==2*len(measured)
    for q in rows:q.update(candidate=links[q['trace']])
    pts=[x for f in sorted(data.glob('*_?.csv')) for x in table(f)]
    save(out/'S52_positive_test.csv',rows);save(out/'S53_support_points.csv',pts)
    for k,title in [('summary','S54_positive_campaign'),('paths','S55_positive_paths'),('anchors','S56_positive_markers'),('samples','S57_positive_clocks')]:
        records=[r[k]] if k=='summary' else r[k]
        if records:save(out/(title+'.csv'),records)
if __name__=='__main__':
    for m in sys.argv[1:]:{'trial':trial,'dense':dense,'post':post}[m]()

