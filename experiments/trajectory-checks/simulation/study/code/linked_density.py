"""Additional sensitivity analysis on the two archived regrouping sites and the extra gap request.
Independent new evaluation once per exact (scene, full readback array). No preflight receipt reuse.
Pass one of grid, split, gap or all, and optionally the number of parallel workers. Run join last.
"""
import os,sys,json,gzip,collections,hashlib,time,functools
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor,as_completed
from anchors import read,save,table,sha
from roots import S,digest
from chemclaw_v032.scene import Workcell
from chemclaw_v032.audit import TrajectoryAuditor,Density
from chemclaw_v032.recording import scene_digest
from chemclaw_v032 import audit
O=S.parent/'paper/supplement';T=S/'raw/linked_density';T.mkdir(exist_ok=True)
evaluator=sha(Path(audit.__file__).read_bytes())
keys=['grid-B2-L0','grid-B2-P0','split-B2-L0','split-B2-P0','split-B1-Pgap-3-360-16']
@functools.lru_cache(maxsize=2)
def setting(loc):
    model=Workcell(loc)
    return scene_digest(model),TrajectoryAuditor(model)
def target(h):return T/h[:2]/(h+'.json')
def inspect_group(name):
    if name==keys[-1]:
        k='split-B1-P-3-360-16'
        q=S/'positive_checked/derived/full'/k/'verified.json'
        parent=S/'positive_checked/raw/full'/k
    else:
        q=S/'derived/integrated'/name/'verified.json'
        parent=S/'raw/integrated'/name
    dataset=read(q)
    runs=parent/'runs'/dataset['summary']['run_id']
    ev={e['seq']:e for e in [json.loads(l) for l in (runs/'events.jsonl').open(encoding='utf8')] if e.get('trajectory')}
    prev={x['event_seq']:x['audit'] for x in read(runs/'audit.json')['applied']}
    assert len(ev)==len(prev)==len(dataset['paths'])
    for r in dataset['paths']:
        event=ev[r['seq']];nom=prev[r['seq']]
        assert event['trajectory_sha256']==r['compressed_sha256']
        assert event['step_id']==r['step'] and runs.name==r['run_id']
        assert nom['status']=='passed' and nom['original_samples']==r['frames']
        assert nom['density']=={'joint_deg':.375,'jaw_mm':.125,'object_mm':.5}
        # The scene and the entire ordered frame content, including TCP readbacks, determine the key.
        h=digest([r['scene'],r['frames_sha256']])
        link=dict(case=name,run_id=r['run_id'],index=r['index'],seq=r['seq'],step=r['step'],
               frames_sha256=r['frames_sha256'],scene=r['scene'],evaluation_key=h)
        source=dict(file=str(runs/event['trajectory']),compressed_sha256=r['compressed_sha256'],loc=name.split('-')[0],step=r['step'])
        head=dict(evaluation_key=h,scene=r['scene'],frames_sha256=r['frames_sha256'],evaluator_sha256=evaluator,
              base_samples=r['frames'],nominal_extra=nom['interpolated_samples'])
        yield link,source,head
def collect(labels):
    links=[];unique={}
    for name in labels:
        for q,b,r in inspect_group(name):
            links.append(q);h=q['evaluation_key']
            if h in unique:assert unique[h][0]==r
            else:unique[h]=(r,b)
    return links,unique
def verify(obj):
    head,source=obj
    h=head['evaluation_key'];dest=target(h)
    if dest.exists():
        previous=read(dest)
        assert all(previous['summary'][k]==v for k,v in head.items()) and digest(previous['report'])==previous['summary']['verdict_sha256']
        return previous['summary']['status']
    scene,worker=setting(source['loc'])
    assert scene==head['scene']
    raw=Path(source['file']).read_bytes()
    assert sha(raw)==source['compressed_sha256']
    data=json.loads(gzip.decompress(raw))
    assert data['scene_sha256']==scene and data['step_id']==source['step']
    assert len(data['frames'])==head['base_samples'] and digest(data['frames'])==head['frames_sha256']
    den=Density(.1875,.0625,.25)
    report=worker.evaluate(data['frames'],density=den)
    assert report['original_samples']==head['base_samples']
    row=dict(**head,dense_extra=report['interpolated_samples'],verified_fk=report['verified_fk_readbacks'],
         joint_deg=den.joint_deg,jaw_mm=den.jaw_mm,object_mm=den.object_mm,status=report['status'],
         issue_counts=json.dumps(report['continuity_or_limit_issues'],sort_keys=True),
         illegal_pairs=len(report['illegal_pairs']),unresolved_pairs=len(report['unresolved_pairs']),
         max_illegal_depth_mm=report['max_illegal_penetration_mm'],verdict_sha256=digest(report))
    dest.parent.mkdir(exist_ok=True)
    tmp=dest.with_suffix(f'.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(dict(summary=row,report=report),allow_nan=False),encoding='utf8')
    if dest.exists():
        assert read(dest)['summary']==row
        tmp.unlink()
    else:tmp.replace(dest)
    if row['status']!='passed':print('Tighter density issue',row,flush=True)
    return row['status']
def main():
    arg=sys.argv[1] if len(sys.argv)>1 else 'all'
    labels={'grid':keys[:2],'split':keys[2:4],'gap':keys[4:],'all':keys,'join':keys,'s0':keys[2:3],'sp':keys[3:4]}[arg]
    links,jobs=collect(labels)
    print(time.strftime('%T'),labels,'paths',len(links),'distinct full readbacks',len(jobs),flush=True)
    if arg=='join':
        measurements=[]
        for h,(head,src) in sorted(jobs.items()):
            result=read(target(h))
            a=result['summary']
            assert all(a[k]==v for k,v in head.items()) and a['verdict_sha256']==digest(result['report'])
            measurements.append(a)
        save(O/'S69_density_results.csv',measurements)
        save(O/'S70_density_links.csv',links)
        print(collections.Counter(r['status'] for r in measurements),{k:sum(t[k] for t in measurements) for k in ['base_samples','nominal_extra','dense_extra']})
        return
    scores=collections.Counter()
    def progress(n,status):
        scores[status]+=1
        if n==1 or n%20==0 or n==len(jobs):print(time.strftime('%T'),arg,n,'of',len(jobs),dict(scores),flush=True)
    pool=int(sys.argv[2]) if len(sys.argv)>2 else 1
    if pool==1:
        for i,item in enumerate(jobs.values(),1):progress(i,verify(item))
    else:
        with ProcessPoolExecutor(max_workers=pool) as workers:
            fs=[workers.submit(verify,obj) for obj in jobs.values()]
            for i,f in enumerate(as_completed(fs),1):progress(i,f.result())
if __name__=='__main__':main()
