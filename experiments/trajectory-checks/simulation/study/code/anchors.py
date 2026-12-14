"""Recover pump anchors directly from gzipped simulator readbacks, including serial B0."""
import csv,gzip,json,sys,itertools,hashlib,statistics as st
from pathlib import Path
from collections import defaultdict
D=Path(__file__).resolve().parents[2]
S=D/'study'
R=D.parent
O=D/'paper/supplement'
O.mkdir(exist_ok=True)
def table(p):
    with p.open(encoding='utf-8-sig',newline='') as f:return list(csv.DictReader(f))
def save(p,r):
    with p.open('w',encoding='utf-8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=r[0].keys());w.writeheader();w.writerows(r)
def sha(b):return hashlib.sha256(b).hexdigest()
def rng(a):return max(a)-min(a)
def close(a,b):assert abs(float(a)-float(b))<=1e-6,(a,b)
def read(p):return json.loads(p.read_bytes())
def recover(folder,case,strategy,legacy=None):
    ev=[json.loads(l) for l in (folder/'events.jsonl').open(encoding='utf8')]
    rid=folder.name
    plan=read(folder/'protocol.json')
    world=read(folder/'final_world.json')
    assert rid==world['run_id'] and world['status']=='completed'
    groups={s:g['id'] for g in plan['groups'] if g['phase']=='synthesis' for s in g.get('sample_ids',[g['sample_id']])}
    assert len(groups)==9
    steps={s['id']:s for s in plan['steps']}
    samples=[]; anchors=[]
    for sid,group in sorted(groups.items()):
        z=world['samples'][sid]['target']['working_sample_id']
        results={}
        for kind in ('dispense','aspirate'):
            add=kind=='dispense'
            candidates=[x for x in ev if x['kind']=='liquid.'+kind+'.committed' and steps[x['step_id']]['vial_id']=='V-'+sid and
                         ((add and x['reagent_origin_id']=='V-'+z) or (not add and x['source_id']=='V-'+sid))]
            assert len(candidates)==1,(rid,sid,kind,len(candidates))
            x=candidates[0];step=steps[x['step_id']]
            payload=(folder/x['trajectory']).read_bytes()
            assert sha(payload)==x['trajectory_sha256']
            data=json.loads(gzip.decompress(payload))
            assert data['step_id']==step['id'] and data['run_id']==rid and data['scene_sha256']==world['scene_sha256']
            frames=data['frames']
            marks=[i for i,f in enumerate(frames) if (f.get('mark') or {}).get('kind')==kind]
            assert len(marks)==1 and marks[0]>0
            j=marks[0]
            mark=frames[j]['mark']
            assert all(step[key]==mark[key] for key in ('vial_id','tip_id','volume_uL'))
            assert mark['volume_uL']==(500 if add else 100)
            onset,finish=frames[j-1]['t_s'],frames[j]['t_s']
            close(finish-onset,mark['volume_uL']/step['speed_uL_s'])
            close(x['duration_s'],frames[-1]['t_s'])
            origin=x['campaign_time_s']-x['duration_s']
            close(origin,ev[x['seq']-2]['campaign_time_s'])
            stamp=origin+(onset if add else finish)
            anchor='start' if add else 'draw'
            if strategy!='B0':close(stamp,x['pump_time_s'])
            else:assert 'pump_time_s' not in x or x['pump_time_s'] is None
            recorded=world['samples'][sid]['reaction_started_s' if add else 'sampled_at_s']
            close(recorded,x['campaign_time_s'] if strategy=='B0' else stamp)
            if legacy:
                ref=legacy[sid]
                assert x['seq']==int(ref['start_seq' if add else 'sample_seq'])
                close(ref[anchor+'_s'],recorded)
            results[anchor]=(stamp,recorded)
            anchors.append(dict(case=case,run_id=rid,sample=sid,policy=strategy,group=group,event=x['seq'],step=step['id'],
                            anchor=anchor,vial=mark['vial_id'],tip=mark['tip_id'],working_source=z,volume_uL=mark['volume_uL'],
                            rate_uL_s=step['speed_uL_s'],commit_s=x['campaign_time_s'],duration_s=x['duration_s'],
                            mark_index_zero_based=j,pre_mark_s=onset,mark_s=finish,reconstructed_s=stamp,
                            native_s=recorded,native_basis='commit' if strategy=='B0' else 'pump',
                            compressed_sha256=sha(payload),scene_sha256=data['scene_sha256']))
        (a,a0),(b,b0)=results['start'],results['draw']
        delay=b-a-1800
        samples.append(dict(case=case,run_id=rid,layout=world['layout_id'],policy=strategy,sample=sid,group=group,
                            start_s=a,draw_s=b,age_s=b-a,delay_s=delay,native_delay_s=b0-a0-1800,correction_s=(b-a)-(b0-a0)))
    print(case,round(st.mean(s['delay_s'] for s in samples),5),round(rng([s['age_s'] for s in samples]),5),flush=True)
    return anchors,samples
if __name__=='__main__':
    base=R/'Paper_Timing_20261213/00_evidence'
    prior=table(base/'samples.csv');runs=table(base/'runs.csv')
    aa=[];ss=[]
    for row in runs:
        if row['status']!='completed':continue
        case=row['case'];p=R/row['path'];c=S/'derived'/(case+'-markers.json')
        if c.exists():a,s=read(c)
        else:
            a,s=recover(p,case,row['policy'],{x['sample']:x for x in prior if x['case']==case})
            c.write_text(json.dumps([a,s],indent=1)+'\n',encoding='utf8')
        aa+=a;ss+=s
    assert len(aa)==504 and len(ss)==252
    save(O/'S07_pump_markers.csv',aa);save(O/'S08_common_clock.csv',ss)
    print('PASS',len(aa),'anchors',len(ss),'parents',sum(s['policy']=='B0' for s in ss),'B0')
    for row in runs:
        if row['status']!='completed' or not row['case'].endswith('r1'):continue
        sel=[s for s in ss if s['case']==row['case']]
        print(row['case'],*[round(v,3) for v in (st.mean(s['delay_s'] for s in sel),max(s['delay_s'] for s in sel),rng([s['age_s'] for s in sel]),st.mean(s['correction_s'] for s in sel))])
