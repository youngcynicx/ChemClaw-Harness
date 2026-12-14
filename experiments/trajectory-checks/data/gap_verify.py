"""Validate the additional geometric condition under L and P on the same input.
S97-S99 record the late-check follow-up and both candidate traces. The
supplied records allow verification of identities and counts, not the original IK.
"""
from budget import read
import collections,hashlib,json,math
if not __debug__:raise RuntimeError('Enable assertions')
def sha(a):
    return hashlib.sha256(json.dumps(a,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
def verify():
    e,=read(54);l,=read(97)
    assert {l['case'],e['case']}=={'split-B1-Lgap-3-1080-16','split-B1-Pgap-3-360-16'}
    assert e['gate']=='P' and l['gate']=='L' and e['limit_G']=='360' and l['limit_G']=='1080'
    assert e['limit_C']==l['limit_C']=='16' and l['initial_store_empty']=='1' and l['evaluation_workers']=='3'
    assert l['targets_sha256'] in {z['targets_sha256'] for z in read(59)}
    assert l['run_id'] not in {z['run_id'] for n in [59,82,92] for z in read(n)}
    assert float(l['pair_threshold_mm'])==0.1
    assert l['replay_exact']==l['liquid_conserved']=='1' and l['pending']=='0'
    cols={z['candidate']:z for z in read(52) if z['density_factor']=='1'}
    assert set(cols)=={'13','15'}
    assert {e['additional_source'] for e in cols.values()}=={l['measurement_sha256']}
    attempts=read(99)
    assert {t['case'] for t in attempts}=={l['case'],e['case']}
    assert len(attempts)==int(l['work_C'])+int(e['work_C'])
    first={}
    for z in [l,e]:
        g=z['gate']
        group=[r for r in attempts if r['case']==z['case']]
        menu={r['candidate']:r for r in read(41) if r['gate']==g}
        prior=used=event=0
        for i,x in enumerate(group,1):
            assert x['C']==str(i) and x['gate']==g and x['run_id']==z['run_id']
            assert int(x['event'])>event;event=int(x['event'])
            y=menu[str(i)]
            if g=='P' and i==13:
                assert int(x['G_inc'])==1+len(x['moves'].split())==4
            else:assert x['G_inc']==y['G']
            for k in ('moves','layout_M01_to_M05'):assert x[k]==y[k]
            if i not in (13,15):
                assert x['outcome']=='rejected' and x['pair_trace']==x['pair_passed']==x['pair_minimum_bound_mm']==''
                assert x['opening_verified']=='0'
                assert all(x[k]==y[k] for k in ('reason','step','kind')),(x,y)
            else:
                assert y['accepted']=='1'
                u=cols[str(i)]
                assert x['pair_trace']==u['trace'] and x['pair_passed']==u['at_least_0p1']
                assert x['sample_count']==str(int(u['base'])+int(u['extra']))
                assert abs(float(x['pair_minimum_bound_mm'])-float(u['minimum_bound_mm']))<1.e-9
                assert int(x['pair_passed'])==int(float(x['pair_minimum_bound_mm'])>=float(l['pair_threshold_mm']))
                if i==13:
                    assert x['step']=='WORK-01-01-open_vial' and x['outcome']=='rejected'
                    assert x['verified_before_event']=='3' and x['pair_passed']=='0'
                if i==15:
                    assert x['outcome']=='selected' and x['pair_passed']=='1'
                    assert x['verified_before_event']=='66' and x['opening_verified']=='1'
                used+=1
            prior+=int(x['G_inc'])
            assert int(x['G'])==prior
        assert used==2 and len(group)==int(z['work_C'])==15 and prior==int(z['work_G'])
        assert z['work_complete']=='1'
        first[g]=group
    r0,=[z for z in read(13) if z['case']=='split-B1-L-3-360-16']
    assert r0['run_id']==l['first_six_reference'] and l['matching_rejections']=='6'
    assert int(first['L'][5]['G'])==353 and int(first['L'][6]['G'])>360
    assert not any(z['pair_trace'] for z in first['L'][:7]) and r0['paths']=='0' and r0['work_C']=='7'
    assert l['work_G']=='945' and e['work_G']=='113'
    assert int(l['work_G'])-int(e['work_G'])==sum(int(i['G_inc'])-int(j['G_inc']) for i,j in zip(first['L'][:14],first['P'][:14],strict=True))==832
    a,b=read(55),read(98)
    assert len(b)==int(l['paths']) and abs(sum(float(x['duration_s']) for x in b)-float(l['prefix_active_s']))<1e-6
    assert int(l['working_paths'])==sum(t['step'].startswith('WORK-01') for t in b)
    assert int(l['protocol_done'])+int(l['relocations'])==int(l['archive_actions'])+len(b)
    assert len({z['seq'] for z in b})==len(b)==len(a)
    fields=('index','step','kind','duration_s','campaign_s','frames','scene','frames_sha256','preflight_sha256')
    for i,(x,y) in enumerate(zip(a,b,strict=True),1):
        assert int(y['index'])==i and all(x[k]==y[k] for k in fields)
        assert y['run_id']==l['run_id'] and y['scene']==l['scene_sha256'] and y['case']==l['case']
        assert x['compressed_sha256']!=y['compressed_sha256']
    assert l['status']==e['status']=='completed' and l['archives']==e['archives']=='18'
    assert abs(float(l['total_s'])-float(e['total_s']))<1.e-6
    assert abs(float(l['prefix_active_s'])+float(l['prefix_wait_s'])-float(l['total_s']))<1.e-6
    assert l['anchors_matched']==l['samples_matched']=='1'
    m=read(56);c=read(57)
    for k,data,fields in [('anchors',m,['sample','anchor','step','duration_s','mark_s','reconstructed_s','scene_sha256']),
                           ('samples',c,['sample','start_s','draw_s','age_s','delay_s'])]:
        assert sha([[t[v] for v in fields] for t in data])==l[k+'_sha256']
    markers={(x['sample'],x['anchor']):x for x in m}
    assert len(markers)==sum(bool(x['anchor']) for x in b)==18
    for y in b:
        if not y['anchor']:continue
        x=markers.pop((y['sample'],y['anchor']))
        assert all(x[k]==y[k] for k in ['step','duration_s','pre_mark_s','mark_s','reconstructed_s'])
        used=y['pre_mark_s'] if y['anchor']=='start' else y['mark_s']
        assert abs(float(y['campaign_s'])-float(y['duration_s'])+float(used)-float(y['reconstructed_s']))<1.e-6
    assert not markers
    print('Extra separation, original order. L and P calls',l['work_G'],e['work_G'],'same motion and times',len(b),'matched markers',len(m))
    return l,e
if __name__=='__main__':verify()
