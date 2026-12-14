"""Recompute dense checks from every applied frame of the matched full Split campaign.
Twice the nominal sampling density (half the three subdivision thresholds), no receipt reuse.
"""
import os,sys,hashlib,json,gzip,time,collections
from pathlib import Path
from anchors import read,save,table,sha
from roots import S,digest
from chemclaw_v032.scene import Workcell
from chemclaw_v032.audit import TrajectoryAuditor,Density
from chemclaw_v032.recording import scene_digest
from chemclaw_v032 import audit
D=S.parent;dest=D/'paper/supplement'
case='split-B1-P-3-360-16'
T=S/'raw/reaudit';T.mkdir(exist_ok=True)
v=read(S/'derived/full'/case/'verified.json')
paths=v['paths'];assert len(paths)==377
p=S/'raw/full'/case/'runs'/v['summary']['run_id']
evidence={x['event_seq']:x['audit'] for x in read(p/'audit.json')['applied']}
a=Workcell('split');h=scene_digest(a)
evaluator=sha(Path(audit.__file__).read_bytes())
auditor=TrajectoryAuditor(a)
den=Density(.1875,.0625,.25)
def evaluate(r):
    n=r['index'];dst=T/f'{n:04d}.json'
    loc=next_name[r['seq']]
    f=p/loc
    assert sha(f.read_bytes())==r['compressed_sha256'] and r['scene']==h
    if dst.exists():
        row=read(dst)['summary']
        assert row['case']==case and row['evaluator']==evaluator and row['frames_sha256']==r['frames_sha256']
        return row
    doc=json.loads(gzip.decompress(f.read_bytes()))
    frames=doc['frames']
    assert digest(frames)==r['frames_sha256'] and doc['scene_sha256']==h and doc['step_id']==r['step']
    old=evidence[r['seq']]
    assert old['status']=='passed' and old['density']=={'joint_deg':.375,'jaw_mm':.125,'object_mm':.5}
    report=auditor.evaluate(frames,density=den)
    assert report['original_samples']==len(frames)==old['original_samples']
    row=dict(case=case,run_id=r['run_id'],index=n,seq=r['seq'],step=r['step'],kind=r['kind'],
             frames_sha256=r['frames_sha256'],evaluator=evaluator,base_samples=len(frames),
             nominal_extra=old['interpolated_samples'],dense_extra=report['interpolated_samples'],
             verified_fk=report['verified_fk_readbacks'],status=report['status'],
             joint_deg=den.joint_deg,jaw_mm=den.jaw_mm,object_mm=den.object_mm,
             joint_margin_deg=report.get('minimum_joint_limit_margin_deg'),slide_margin_mm=report.get('minimum_slide_limit_margin_mm'),
             issue_counts=json.dumps(report['continuity_or_limit_issues'],sort_keys=True),
             illegal_pairs=len(report['illegal_pairs']),max_illegal_depth_mm=report['max_illegal_penetration_mm'],
             unresolved_pairs=len(report['unresolved_pairs']),verdict_sha256=digest(report))
    dst.write_text(json.dumps(dict(summary=row,audit=report)),encoding='utf8')
    if report['status']!='passed':print('DENSE VERDICT',n,row,flush=True)
    return row
if __name__=='__main__':
    next_name={x['seq']:x['trajectory'] for x in [json.loads(line) for line in (p/'events.jsonl').open(encoding='utf8')] if x.get('trajectory')}
    mode=sys.argv[1] if len(sys.argv)>1 else 'all'
    records=[]
    for r in paths:
        if mode=='odd' and not r['index']%2:continue
        if mode=='even' and r['index']%2:continue
        records.append(evaluate(r))
        if len(records)==1 or len(records)%10==0:
            print(time.strftime('%T'),mode,'step',r['index'],collections.Counter(x['status'] for x in records),flush=True)
    if mode=='all':
        assert len(records)==len(paths)
        save(dest/'S40_applied_reaudit.csv',records)
        print('Complete',len(records),collections.Counter(x['status'] for x in records),
              {k:sum(x[k] for x in records) for k in ('base_samples','nominal_extra','dense_extra','verified_fk')},flush=True)

