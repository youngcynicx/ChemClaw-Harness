"""Verify every B2 factorial run, its search counters, and the archived L0 execution controls."""
from pathlib import Path
import csv,sys,json,hashlib,gzip,time,collections
from full_post import S,D,out,inspect
from anchors import read,table,save,close,sha
from roots import digest
I=S/'derived/integrated';I.mkdir(exist_ok=True)
orig=S/'derived/archived';orig.mkdir(exist_ok=True)
raw=S/'raw/integrated'
locations=('grid','split','services')
def archived(loc):
    folder=orig/loc
    folder.mkdir(exist_ok=True)
    case=loc+'-B2-r1'
    p=next((D.parent/'ChemClaw_Harness_v0.3.2/evidence/matrix'/case/'runs').iterdir())
    events=[json.loads(l) for l in (p/'events.jsonl').open(encoding='utf8')]
    b=[e for e in events if e.get('trajectory')]
    archived=[r for r in table(D/'00_evidence/trajectories.csv') if r['case']==case]
    grid=table(out/'S05_paired_frames.csv') if loc=='grid' else None
    paths=[]
    for i,(x,a) in enumerate(zip(b,archived,strict=True),1):
        assert x['run_id']==a['run_id']==p.name and x['seq']==int(a['seq']) and x['step_id']==a['step']
        f=folder/f'{i:04d}.json'
        if f.exists():
            item=read(f)
        else:
            rb=(p/x['trajectory']).read_bytes()
            assert sha(rb)==a['sha256']==x['trajectory_sha256']
            if grid:
                y=grid[i-1]
                assert int(y['base_seq'])==x['seq'] and y['step']==x['step_id']
                h=y['base_frames']
            else:
                data=json.loads(gzip.decompress(rb))
                assert data['step_id']==x['step_id'] and data['run_id']==p.name
                h=digest(data['frames'])
            item=dict(case=case,run_id=p.name,index=i,seq=x['seq'],step=x['step_id'],duration_s=x['duration_s'],
                      campaign_s=x['campaign_time_s'],scene=read(p/'initial-readback.json')['scene_sha256'],
                      compressed_sha256=a['sha256'],frames_sha256=h,preflight_sha256=x['audit']['dense_preflight_sha256'])
            f.write_text(json.dumps(item),encoding='utf8')
            if i%50==0:print(time.strftime('%T'),loc,'archived',i,flush=True)
        assert item['compressed_sha256']==a['sha256'] and item['run_id']==p.name
        paths.append(item)
    (folder/'paths.json').write_text(json.dumps(paths),encoding='utf8')
    print('Prepared reference',loc,len(paths),flush=True)
def same(a,b):
    return all(a[k]==b[k] for k in ('index','step','duration_s','scene','frames_sha256','preflight_sha256'))
def compare(a,b):
    count=0;times=0
    for x,y in zip(a,b):
        if not same(x,y):break
        count+=1
        if abs(x['campaign_s']-y['campaign_s'])<1e-6:times+=1
    return dict(reference=a[0]['case'] if a else '',comparison=b[0]['case'] if b else '',ref_paths=len(a),other_paths=len(b),
                equal_prefix=count,equal_clocks_in_prefix=times,all_motion_equal=int(count==len(a)==len(b) and count>0),
                next_ref=a[count]['step'] if count<len(a) else '',next_other=b[count]['step'] if count<len(b) else '')
def combine():
    rows=[read(p) for p in sorted(I.glob('*/verified.json'))]
    z={r['summary']['case']:r for r in rows}
    for k,name in [('summary','S33_integrated'),('paths','S34_integrated_paths'),('anchors','S35_markers'),
                   ('samples','S36_delay'),('ledger','S37_search_ledger')]:
        j=[r for row in rows for r in ([row[k]] if k=='summary' else row[k])]
        if j:save(out/(name+'.csv'),j)
    pairs=[];original=[]
    for loc in locations:
        f=orig/loc/'paths.json'
        if f.exists():original+=read(f)
        if (loc+'-B2-L0') not in z:continue
        base=z[loc+'-B2-L0']['paths']
        if f.exists():
            a=compare(read(f),base)
            assert a['all_motion_equal'] and a['equal_clocks_in_prefix']==len(base),a
            pairs.append(a)
        for x,y in [('L0','P0'),('L0','L1'),('L0','P1'),('P0','P1'),('L1','P1'),('L1','P0')]:
            tags=[loc+'-B2-'+q for q in (x,y)]
            if all(t in z for t in tags):pairs.append(compare(*[z[t]['paths'] for t in tags]))
    if pairs:save(out/'S38_motion_prefix.csv',pairs)
    if original:save(out/'S39_original_controls.csv',original)
    print('Verified results',len(rows),'comparisons',len(pairs),flush=True)
    return len(rows)
def process():
    for loc in locations:
        for m in ('L0','P0','L1','P1'):
            key=loc+'-B2-'+m
            if (raw/key/'validation.json').is_file() and not (I/key/'verified.json').is_file():
                inspect(key,True)
                combine()
if __name__=='__main__':
    if 'archive' in sys.argv:
        for loc in locations:
            if not (orig/loc/'paths.json').is_file():archived(loc)
            combine()
    if 'verify' in sys.argv:
        for p in sorted(I.glob('*/verified.json')):inspect(p.parent.name,True)
    if 'process' in sys.argv:process()
    if 'final' in sys.argv:
        assert combine()==12
        assert len(table(out/'S38_motion_prefix.csv'))==21
        assert len(table(out/'S39_original_controls.csv'))==915
    else:combine()

