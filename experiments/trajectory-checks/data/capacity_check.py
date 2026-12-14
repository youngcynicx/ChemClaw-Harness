"""Compare two cold application requests against D0 projections.
The initial layout, query, interpreter path and generation budget are fixed.
The candidate limits are 16 and 44. No motion is inferred from a projection.
"""
import hashlib,json
from collections import defaultdict
from budget import read
if not __debug__:raise RuntimeError('Enable assertions.')
def group(n):
    out=defaultdict(list)
    for row in read(n):out[row['case']].append(row)
    return out
def sha(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,allow_nan=False,separators=(',',':')).encode()).hexdigest()
def verify():
    r=read(92)
    seq,marks,samples,attempts=[group(n) for n in range(93,97)]
    assert len(r)==len({x['run_id'] for x in r})==2 and {z['limit_C'] for z in r}=={'16','44'}
    assert len({(z['targets_sha256'],z['first_steps_sha256'],z['first_group_sha256']) for z in r})==1
    assert r[0]['targets_sha256'] in {t['targets_sha256'] for t in read(59)}
    keys={z['case'] for z in r}
    assert set(attempts)==keys and set(seq)<=keys and set(marks)==set(samples)<=keys
    assert not keys & {t['case'] for i in (59,82) for t in read(i)}
    for req in r:
        case=req['case'];cap=int(req['limit_C'])
        assert case=='d0_xm30-B1-E-3-360-'+str(cap)
        assert (req['layout'],req['policy'],req['gate'],req['work_width'],req['limit_G'])==('d0_xm30','B1','E','3','360')
        assert req['first_members']=='W32+W64+W80' and req['first_operations']=='63'
        assert req['pending']=='0' and req['liquid_conserved']==req['replay_exact']=='1'
        base=79 if cap==16 else 89
        proj,=[x for x in read(base) if x['layout']==req['layout'] and x['gate']==req['gate']]
        assert proj['cap_C']==str(cap) and int(proj['G'])<=360
        assert (proj['G'],proj['C'],proj['planned'])==(req['work_G'],req['work_C'],req['work_complete'])
        prev=[t for t in read(base+1) if t['key']==proj['key']]
        details=attempts[case];s=0;last=0
        assert len(details)==len(prev)==int(req['work_C'])
        for a,b in zip(details,prev,strict=True):
            assert a['run_id']==req['run_id'] and int(a['event'])>last and a['child']=='1'
            last=int(a['event'])
            s+=int(a['G_inc'])
            assert s==int(a['G'])
            assert all(a[k]==b[k] for k in ('C','group','local','G','G_inc','reason','step','kind','moves','layout_M01_to_M05')),(a,b)
            assert a['outcome']==('selected' if b['outcome']=='selected' else 'rejected')
        assert s==int(req['work_G'])
        paths=seq[case]
        assert int(req['paths'])==len(paths)
        assert all(v['run_id']==req['run_id'] and v['scene']==proj['scene_sha256'] and int(v['index'])==j for j,v in enumerate(paths,1))
        work=[v for v in paths if v['step'].startswith('WORK-01')]
        assert len(work)==int(proj['prefix_steps'])==int(req['working_paths'])
        if proj['planned']=='1':
            assert req['work_vials']=='3' and cap==44 and details[-1]['outcome']=='selected'
            motions=[v for v in read(base+2) if v['key']==proj['key'] and v['C']==proj['C']]
            for pos,(v,w) in enumerate(zip(work,motions,strict=True),1):
                assert int(w['position'])==pos and w['passed']=='1' and v['step']==w['step']
                assert v['preflight_sha256']==w['preflight_sha256'] and v['frames']==w['n_frames']
                assert abs(float(v['duration_s'])-float(w['duration_s']))<=1.e-6
            assert sha([[t['step'],t['preflight_sha256'],float(t['duration_s'])] for t in work])==proj['prefix_sha256']
        else:
            assert cap==16 and not paths and not req['first_motion_seq'] and req['reason']==proj['reason']=='budget_exhausted'
        if req['status']=='completed':
            assert req['archives']=='18' and len(marks[case])==18 and len(samples[case])==9
            assert abs(sum(float(t['duration_s']) for t in paths)+float(req['prefix_wait_s'])-float(req['total_s']))<=1.e-6
        else:assert not req['total_s'] and req['reason'] and not marks[case] and not samples[case]
        print(case,'calls',s,'candidates',len(details),'working',len(work),'applied',len(paths),req['status'])
    return {z['limit_C']:z for z in r}
if __name__=='__main__':verify()
