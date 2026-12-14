"""Independently verify the one-slot tests using the exported observations.
Uses Python 3.10+, standard library, with assertions enabled.
"""
from pathlib import Path
import sys,math,csv,json,hashlib,collections,itertools,re
from budget import read
from cadence_replay import by,catalogue,recover_inputs,simulate,boundaries
from position_fit import replay,sparse_positions
D=Path(__file__).resolve().parent
if not __debug__:raise RuntimeError('Assertions required')
def sha(x):
    return hashlib.sha256(json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
def approx(a,b,tol=1e-6):assert abs(float(a)-float(b))<tol,(a,b)
def recipe(data):
    base=next(t for t in data if t['layout']=='split')
    assert len(data)==9 and len({t['scene_sha256'] for t in data})==9
    run=next(t for t in read(18) if t['key']=='alt-split-B1-3-E')
    for k in ('scene_sha256','program_sha256','layout_sha256'):assert base[k]==run[k]
    expected=set(itertools.product(('clamp','D2'),'xy',(-30,30)))
    measured={(t['item'],t['axis'],int(t['signed_mm'])) for t in data if t['layout']!='split'}
    assert measured==expected
    reference={'clamp':(195,-5),'M04':(-26,145),'D2':(-26,145)}
    for t in data:
        for q in reference:
            for i,a in enumerate('xy'):
                changes= t['item']==('D2' if q=='M04' else q) and a==t['axis']
                value=reference[q][i]+(int(t['signed_mm']) if changes else 0)
                for k in ('body','target'):approx(t[f'{q}_{k}_{a}_mm'],value)
def check_record(r,cs,ms,limit=16):
    assert int(r['cap_G'])==(1080 if r['series'] in ('slot','opening') else 67*limit) and int(r['cap_C'])==limit and r['strategy']=='B1' and r['width']=='3'
    assert (r['extra_positions']=='1 2 3')==(r['gate']=='S')
    assert r['initial']=='passed' or r['reason']=='initial_rejected'
    if r['initial']!='passed':assert not cs and not ms and r['planned']=='0'
    assert int(r['C'])==len(cs)<=limit and int(r['G'])==len(ms)<=67*limit
    g=a=b=u=p=hits=0
    row=by(ms,'C');selected=[]
    for j,c in enumerate(cs,1):
        assert int(c['C'])==j
        skills=row[str(j)]
        assert len(skills)==int(c['G_inc'])
        sizes=list(map(int,c['block_sizes'].split()))
        assert len(sizes)==int(c['batches']) and sum(sizes)==int(c['offered']) and all(x>0 for x in sizes)
        seq=[str(k) for k,size in enumerate(sizes,1) for _ in range(size)]
        seq+=['']*(len(skills)-len(seq))
        assert seq==[s['offered_block'] for s in skills]
        reports=[s for s in skills if s['passed']!='']
        assert len(reports)==int(c['A_inc']) and reports==skills[:len(reports)]
        assert all(s['passed']=='1' for s in reports[:-1])
        assert bool(reports and reports[-1]['passed']=='0')==(c['outcome']=='audit')
        assert sha([[s['step'],int(s['n_frames']) if s['n_frames'] else None] for s in skills])==c['calls_sha256']
        assert sha([[s['step'],s['preflight_sha256'],int(s['passed'])] for s in reports])==c['audits_sha256']
        for h,s in enumerate(skills,1):
            assert int(s['position'])==h and int(s['G'])==g+h
            if c['outcome']=='generation' and h==len(skills):
                assert not s['n_frames'] and not s['preflight_sha256']
            else:
                assert re.fullmatch('[a-f0-9]{64}',s['preflight_sha256']) and int(s['n_frames'])>0
            if c['outcome']=='selected':
                assert j==len(cs) and s['passed']=='1' and float(s['duration_s'])>=0
                selected.append([s['step'],s['preflight_sha256'],float(s['duration_s'])])
            else:assert not s['duration_s']
        hits+=sum(int(s['cache_hit']) for s in reports)
        poses=sum(int(s['base_poses'])+int(s['interpolated']) for s in reports)
        assert poses==int(c['poses'])
        g+=len(skills);a+=len(reports);b+=len(sizes);u+=sum(sizes);p+=poses
        assert int(c['G'])==g and int(c['A'])==a
    for local,k in zip((g,a,b,u,p,hits),('G','A','batches','offered','logical_poses','hits')):assert int(r[k])==local
    assert int(r['planned'])==int(bool(selected)) and len(selected)==int(r['prefix_steps'])
    assert int(r['within_360_16'])==int(bool(selected) and g<=360 and len(cs)<=16)
    if r['initial']=='passed':assert sha(selected)==r['prefix_sha256']
    approx(sum(s[2] for s in selected),r['prefix_duration_s'])
    return row
def verify_one(loc,design,rows,candidates,observations,complete):
    devices=[d.copy() for d in read(44) if d['layout']=='split']
    d2=next(d for d in devices if d['dock']=='D2')
    for a in 'xy':d2[a+'_mm']=design['D2_target_'+a+'_mm']
    enumerated=list(catalogue(devices))
    attempts={};details={};runs={}
    for row in rows:
        key=row['key'];gate=row['gate'];runs[gate]=row
        for k in ('scene_sha256','layout_sha256','program_sha256'):assert design[k]==row[k]
        attempts[gate]=cs=candidates[key]
        details[gate]=check_record(row,cs,observations[key])
        for j,c in enumerate(cs):
            assert (c['moves'],c['layout_M01_to_M05'])==enumerated[j][:2],(loc,j,gate,c)
    if not complete and len(runs)!=5:return
    assert len(runs)==len(rows)==5 and set(runs)=={'L','P','S','E','F3'}
    for k in ['initial','C','planned','prefix_sha256','prefix_steps','overlay_sha256']:
        assert len({r[k] for r in runs.values()})==1,(loc,k)
    if runs['E']['initial']!='passed':
        print(loc,'initial check stopped every search');return
    if runs['E']['planned']=='0':assert len(attempts['E'])==min(len(enumerated),16)
    inputs=[];paired=0
    for j,(late,eager) in enumerate(zip(attempts['L'],attempts['E'],strict=True)):
        c=str(j+1)
        check_log=[s for s in details['E'][c] if s['passed']!='']
        case=recover_inputs(late,eager,check_log,63);inputs.append(case)
        m,n,f,bad,_=case
        for gate in runs:
            record=attempts[gate][j]
            z=replay((1,2,3),case) if gate=='S' else simulate(gate,case)
            assert z==tuple(int(record[k]) for k in ['G_inc','A_inc','batches','offered','poses'])+(record['outcome'],)
            ends=(1,2,3,n) if gate=='S' else boundaries(gate,m,n)
            sizes=[];last=0
            for end in ends:
                if end<=z[3]:
                    sizes.append(end-last);last=end
            assert sizes==list(map(int,record['block_sizes'].split()))
            for item,ref in zip(details[gate][c],details['L'][c]):
                for k in ('step','kind','n_frames','preflight_sha256'):assert item[k]==ref[k],(loc,j,k)
                if gate!='L' and item['n_frames']:paired+=1
            checks=[s for s in details[gate][c] if s['passed']!='']
            assert len(checks)<=len(check_log)
            for item,ref in zip(checks,check_log):
                for k in ('passed','base_poses','interpolated'):assert item[k]==ref[k]
    gap=int(runs['S']['G'])-int(runs['E']['G'])
    assert gap>=0 and (gap==0)==set(sparse_positions(inputs)).issubset((1,2,3))
    print(loc,'planned',runs['L']['planned'],'G L/P/E/S/F3',*(runs[g]['G'] for g in ('L','P','E','S','F3')),
          'S / E blocks',runs['S']['batches'],runs['E']['batches'],'first failures',sparse_positions(inputs),'matching generated pairs',paired)
def extensions(designs,rows,attempts,detail,complete):
    targets={t['layout']:t for t in rows if t['gate']=='E' and t['initial']=='passed' and t['planned']=='0'}
    if complete:deep,items,calls=(read(n) for n in (66,67,68))
    else:
        def local(i):
            with next((D.parents[1]/'study/sparse/probes').glob(f'S{i}_*.csv')).open(encoding='utf-8-sig',newline='') as f:
                return list(csv.DictReader(f))
        if not list((D.parents[1]/'study/sparse/probes').glob('S66_*.csv')):return
        deep,items,calls=(local(i) for i in (66,67,68))
    if complete:assert len(deep)==len(targets) and {r['layout'] for r in deep}==set(targets)
    assert {r['key'] for r in items+calls}=={r['key'] for r in deep}
    for t in deep:
        loc=t['layout']
        original=targets[loc]
        for k in ('scene_sha256','program_sha256','layout_sha256','overlay_sha256'):assert original[k]==t[k]
        design=next(r for r in designs if r['layout']==loc)
        devices=[d.copy() for d in read(44) if d['layout']=='split']
        d2=next(d for d in devices if d['dock']=='D2')
        for a in 'xy':d2[a+'_mm']=design['D2_target_'+a+'_mm']
        menu=list(catalogue(devices))
        assert len(menu)==int(t['cap_C']) and int(t['cap_G'])==len(menu)*67 and t['gate']=='E'
        steps=[r for r in items if r['key']==t['key']]
        moves=[r for r in calls if r['key']==t['key']]
        groups=check_record(t,steps,moves,limit=len(menu))
        for j,r in enumerate(steps):
            assert (r['moves'],r['layout_M01_to_M05'])==menu[j][:2]
            assert int(r['batches'])==int(r['A_inc'])==int(r['offered'])
            assert all(size=='1' for size in r['block_sizes'].split())
            if r['first_pair']:assert r['outcome']=='audit' and math.isfinite(float(r['first_gap_mm']))
        for a,b in [(attempts[original['key']],steps),(detail[original['key']],moves)]:
            assert len(a)<=len(b)
            for x,y in zip(a,b):assert all(x[k]==y[k] for k in x if k not in ('key','hits','cache_hit'))
        if t['planned']=='0':assert t['reason']=='no_complete_skill_chain_within_candidate_model' and len(steps)==len(menu)
        else:assert len(steps)>int(original['C']) and steps[-1]['outcome']=='selected'
        first=[q for q in moves if q['position']=='1' and q['preflight_sha256']]
        print('Full list',loc,'planned',t['planned'],'tested',len(steps),'of',len(menu),'G',t['G'],
              'distinct first trajectories',len({q['preflight_sha256'] for q in first}),
              'first failed pairs',dict(collections.Counter(x['first_pair'] for x in steps if x['first_pair'])))
def main(complete=True):
    designs=read(60);recipe(designs)
    if complete:
        rows,cs,ms=(read(i) for i in (61,62,63))
        assert len(rows)==40
    else:
        def local(i):
            with next((D.parents[1]/'study/sparse/probes').glob(f'S{i}_*.csv')).open(encoding='utf-8-sig',newline='') as f:
                return list(csv.DictReader(f))
        rows,cs,ms=(local(i) for i in (61,62,63))
    assert len({t['key'] for t in rows})==len(rows)
    assert {t['key'] for t in ms+cs}<={t['key'] for t in rows}
    attempts=by(cs,'key');detail=by(ms,'key')
    for design in designs:
        loc=design['layout']
        if loc=='split':continue
        verify_one(loc,design,[r for r in rows if r['layout']==loc],attempts,detail,complete)
    extensions(designs,rows,attempts,detail,complete)
if __name__=='__main__':main('--partial' not in sys.argv)

