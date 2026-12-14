"""Join the new positive-separation comparison to S54 without duplicating any
historical execution. The earlier Pgap reference already has complete markers.
"""
import json,sys,collections
from pathlib import Path
import full_post as fp
from anchors import read,save,table,sha
from group_index import digest
S=fp.S;out=fp.out
targets={'P':('positive_checked','split-B1-P-3-360-16','split-B1-Pgap-3-360-16'),
         'L':('positive_late','split-B1-L-3-1080-16','split-B1-Lgap-3-1080-16')}
def project(k):
    folder,key,label=targets[k]
    T=S/folder
    fp.S=T
    fp.index=T/'derived/full'
    fp.index.mkdir(exist_ok=True,parents=True)
    root=T/'raw/full'/key
    spec=read(T/'spec.json')
    assert spec['workers']==3 and spec['threshold_mm']==.1
    assert spec['measurement_sha256' if k=='L' else 'code_sha256']==sha((S/'code/positive.py').read_bytes())
    settings=read(root/'settings.json')
    assert settings['cold_initial_cache'] and settings['workers']==3 and settings['unmodified_downstream']
    assert settings['work_width']==3 and settings['layout']=='split'
    record=fp.inspect(key) if k=='L' else read(fp.index/key/'verified.json')
    v=record['summary']
    assert v['case']==key and v['gate']==k
    p=root/'runs'/v['run_id']
    ev=[json.loads(l) for l in (p/'events.jsonl').open(encoding='utf8')]
    assert len(ev)==v['events']
    w=read(p/'final_world.json')
    pl=read(p/'protocol.json')
    q={h['id']:h for h in pl['steps']}
    assert pl['groups'][0]['id']=='WORK-01'
    v.update(case=label,pair_threshold_mm=spec['threshold_mm'],step_sha256=digest([q[b] for b in pl['groups'][0]['step_ids']]),
             targets_sha256=digest(pl['targets']),measurement_sha256=sha((S/'code/positive.py').read_bytes()),scene_sha256=w['scene_sha256'],
             evaluation_workers=settings['workers'],initial_store_empty=int(settings['cold_initial_cache']),
             overlay_sha256=settings['overlay'])
    for r in record['paths']:r['case']=label
    tests=[read(n) for n in sorted((T/'observations').glob('*_1.json'))]
    assert all(t['additional_source']==v['measurement_sha256'] for t in tests)
    opening=next((r for r in record['paths'] if r['step']=='WORK-01-01-open_vial'),None)
    index={t['trace']:t for t in tests}
    assert len(index)==len(tests)
    events=[]
    successes=[];used=[];prev=0
    for e in ev:
        if e['kind']=='layout.skill_preflight_verified':
            a=e['candidate']
            assert a['group_id']=='WORK-01' and a['candidate']==len(events)+1
            successes.append(a['step_id'])
            continue
        if e['kind'] not in ('layout.candidate_rejected','layout.selected','campaign.failed'):continue
        if e['kind']=='layout.selected':
            t=e['decision'];n=t['candidates'];result='selected';why='selected'
            assert e['group_id']==t['group']=='WORK-01'
        elif e['kind']=='layout.candidate_rejected':
            t=e['candidate'];n=t['candidate'];result='rejected';why=t['reason']
        else:
            assert e['details']['preflights']==prev
            break
        assert n==len(events)+1
        loc=t['layout']
        info={}
        if result=='selected':
            proof=opening['preflight_sha256']
            info=index[proof]
            assert info['at_least_0p1']==1
        elif why.startswith('Additional projected'):
            info=index[t['details']['trace']]
            assert info['at_least_0p1']==0 and info['minimum_bound_mm']==t['details']['bound_mm']
        if info:used.append(info['trace'])
        events.append(dict(case=label,run_id=v['run_id'],gate=k,C=n,G_inc=t['preflights']-prev,G=t['preflights'],
                event=e['seq'],outcome=result,reason=why,step=t.get('step_id') or '',kind=t.get('kind') or '',
                moves=' '.join(u+'>'+d for u,d in t.get('relocations',[])),layout_M01_to_M05=''.join(loc[m][1:] for m in sorted(loc)),
                verified_before_event=len(successes),opening_verified=int('WORK-01-01-open_vial' in successes),
                pair_trace=info.get('trace',''),pair_minimum_bound_mm=info.get('minimum_bound_mm',''),
                pair_passed=info.get('at_least_0p1',''),sample_count=info['base']+info['extra'] if info else '',
                measurement_s=info.get('additional_seconds','')))
        prev=t['preflights'];successes=[]
        if result=='selected':break
    assert v['work_G']==prev and v['work_C']==len(events) and used==list(index)
    return record,events
def main():
    a,first=project('P');b,second=project('L')
    c=a['summary'];v=b['summary']
    assert v['overlay_sha256']==c['overlay_sha256'] and v['scene_sha256']==c['scene_sha256']
    assert v['step_sha256']==c['step_sha256'] and v['targets_sha256']==c['targets_sha256']
    assert c['case']==table(out/'S54_positive_campaign.csv')[0]['case']
    ref=S/'raw/full/split-B1-L-3-360-16'
    r0=read(ref/'validation.json')
    events=[json.loads(l) for l in (ref/'runs'/r0['run_id']/'events.jsonl').open(encoding='utf8')]
    start=[r['candidate'] for r in events if r['kind']=='layout.candidate_rejected']
    assert len(start)==6 and events[-1]['kind']=='campaign.failed' and events[-1]['reason']=='budget_exhausted'
    for x,y in zip(start,second[:6],strict=True):
        assert (x['candidate'],x['preflights'],x['step_id'],x['reason'])==(y['C'],y['G'],y['step'],y['reason'])
    v.update(first_six_reference=r0['run_id'],matching_rejections=len(start))
    for field,cols in [('anchors',['sample','anchor','step','duration_s','mark_s','reconstructed_s','scene_sha256']),
                       ('samples',['sample','start_s','draw_s','age_s','delay_s'])]:
        left=[[str(t[k]) for k in cols] for t in a[field]]
        right=[[str(t[k]) for k in cols] for t in b[field]]
        v[field+'_matched']=int(left==right)
        v[field+'_sha256']=digest(right)
    by_step={t['event']:t for t in b['anchors']}
    for y in b['paths']:
        z=by_step.get(y['seq'],{})
        if z:assert z['compressed_sha256']==y['compressed_sha256'] and z['step']==y['step']
        for field in ['sample','anchor','pre_mark_s','mark_s','reconstructed_s']:y[field]=z.get(field,'')
    assert sum(bool(y['anchor']) for y in b['paths'])==len(b['anchors'])
    save(out/'S97_late_separation.csv',[v])
    save(out/'S98_separation_paths.csv',b['paths'])
    save(out/'S99_separation_attempts.csv',first+second)
    print('Gap control',v)
if __name__=='__main__':main()
