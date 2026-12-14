"""Check direct trials on the two required racks. Python 3.10+, standard library.
The design records are used only for derivation. No reordering or limit updates.
"""
from pathlib import Path
import sys,math,csv,itertools,collections,contextlib
from budget import read
from cadence_replay import by,catalogue,recover_inputs
from position_fit import replay,examples_from_records
from slot_check import check_record,approx
if not __debug__:raise RuntimeError('Do not disable assertions')
D=Path(__file__).resolve().parent
rules=('E','P','H','S','S4')
def extra(g,m):
    if g=='P':return (m+1,)
    bound={'S':3,'S4':4,'H':m+1,'E':m+63}[g]
    return tuple(range(1,bound+1))
def design_records():
    original=examples_from_records()
    previous={}
    cs=by(read(62),'key')
    obs=by([t for t in read(63) if t['key'].endswith('-E') and t['passed']!=''],'key')
    for d in read(60):
        name=d['layout']
        if name=='split':continue
        a,b=[f'slot-{name}-B1-3-'+g for g in ['L','E']]
        checks=by(obs[b],'C')
        previous[name]=[recover_inputs(x,y,checks[y['C']],63) for x,y in zip(cs[a],cs[b],strict=True)]
    assert len(original)==34 and len(previous)==8
    result=[]
    for cohort in [original,previous]:
        # m, n, failed generation, failed evaluation, pose counts
        group=[q for v in cohort.values() for q in v]
        failure=collections.Counter((q[3],q[3]-q[0]) for q in group if q[3])
        assert all(q[3]<=q[0]+1 for q in group if q[3])
        totals={g:tuple(map(sum,zip(*(replay(extra(g,q[0]),q)[:3] for q in group)))) for g in rules}
        assert totals['E'][0]==totals['H'][0]==totals['S4'][0]
        print('Derivation cases',len(cohort),'first failed verdict (index, index minus moves)',dict(failure),
              'totals (G, A, blocks)',totals)
        result.append(totals)
    return result
def designs(data):
    expected=set(itertools.product(('D0','D4'),'xy',(-30,30)))
    assert len(data)==9 and len({d['scene_sha256'] for d in data})==9
    assert {(d['item'],d['axis'],int(d['signed_mm'])) for d in data if d['layout']!='split'}==expected
    ref=next(r for r in read(18) if r['key']=='alt-split-B1-3-E')
    base=next(d for d in data if d['layout']=='split')
    for k in ('scene_sha256','layout_sha256','program_sha256'):assert base[k]==ref[k]
    assert not ({d['layout'] for d in data if d['layout']!='split'} &
                {d['layout'] for d in read(44)+read(60)})
    for d in data:
        layout=[q.copy() for q in read(44) if q['layout']=='split']
        for dock,rack in [('D0','M01'),('D4','M03')]:
            q=next(t for t in layout if t['dock']==dock)
            assert q['required']=='1' and q['module']==rack
            for a in 'xy':
                delta=int(d['signed_mm']) if d['item']==dock and d['axis']==a else 0
                ref_value=float(q[a+'_mm'])+delta
                for k,l in itertools.product((rack,dock),('body','target')):
                    approx(d[k+'_'+l+'_'+a+'_mm'],ref_value)
                q[a+'_mm']=str(ref_value)
        if d['layout']!='split':yield d,list(catalogue(layout))
def verify_group(d,menu,rows,candidates,steps,complete=True,series='opening',limit=16):
    loc=d['layout']
    r={q['gate']:q for q in rows}
    assert set(r)<=set(rules) and len(rows)==len(r)
    logs={};attempts={}
    for gate,q in r.items():
        assert q['extra_positions']=={'P':'m+1','H':'1 to m+1','S':'1 2 3','S4':'1 2 3 4','E':'each'}[gate]
        assert q['key']==f'{series}-{loc}-B1-3-{gate}' and q['series']==series
        for k in ('scene_sha256','layout_sha256','program_sha256'):assert q[k]==d[k]
        attempts[gate]=cs=candidates[q['key']]
        logs[gate]=check_record(q,cs,steps[q['key']],limit)
        for j,c in enumerate(cs):
            assert (c['moves'],c['layout_M01_to_M05'])==menu[j][:2]
    if not complete and set(r)!=set(rules):return
    assert set(r)==set(rules)
    for k in ['initial','C','planned','prefix_sha256','prefix_steps','overlay_sha256']:
        assert len({q[k] for q in rows})==1,(loc,k)
    e=r['E']
    if e['initial']!='passed':
        print(loc,'initial check rejected for all five rules')
        return r
    if e['planned']=='0':assert len(attempts['E'])==min(len(menu),limit)
    missed=collections.Counter();matched=0
    for j,eager in enumerate(attempts['E']):
        idx=str(j+1);m=len(eager['moves'].split());n=m+63
        u={g:logs[g][idx] for g in r}
        longest=max(u.values(),key=len)
        assert len(longest)<=n
        # Use only observed generations. H, S and P can stop earlier than another rule.
        # No unseen continuation is needed for the five schedules tested here.
        verdicts=[t for t in u['E'] if t['passed']!='']
        bad=len(verdicts) if eager['outcome']=='audit' else None
        if bad:assert verdicts[-1]['passed']=='0'
        f=0 if eager['outcome']=='distance' else len(longest) if not longest[-1]['n_frames'] else None
        data=(m,n,f,bad,[int(t['base_poses'])+int(t['interpolated']) for t in verdicts])
        for gate,q in r.items():
            c=attempts[gate][j]
            points=extra(gate,m)
            z=replay(points,data)
            assert z==tuple(int(c[k]) for k in ('G_inc','A_inc','batches','offered','poses'))+(c['outcome'],),(loc,idx,gate,z)
            done=0;sizes=[]
            for end in sorted(set(points+(n,))):
                if end<=z[3]:sizes.append(end-done);done=end
            assert sizes==list(map(int,c['block_sizes'].split()))
            assert int(c['G_inc'])>=int(eager['G_inc'])
            if bad and bad<n and bad not in points:missed[gate]+=1
            for t,a in zip(u[gate],longest):
                for k in ('step','kind','n_frames','preflight_sha256'):assert t[k]==a[k]
                matched+=1
            for i,t in enumerate(u[gate]):
                if t['passed']=='':continue
                for k in ('passed','base_poses','interpolated'):assert t[k]==verdicts[i][k]
        assert int(attempts['H'][j]['G_inc'])<=int(attempts['P'][j]['G_inc'])
    for gate,q in r.items():
        assert (int(q['G'])>int(e['G']))==bool(missed[gate])
    print(loc,'selection',e['C'] if e['planned']=='1' else 'none','G / blocks',[(g,r[g]['G'],r[g]['batches']) for g in rules],
          'omitted early failures',dict(missed),'calls linked',matched)
    return r
def main(complete=True):
    earlier=design_records()
    assert set(rules)==set(earlier[0])
    if complete:
        rows,attempts,moves=[read(i) for i in (79,80,81)]
        assert len(rows)==40
    else:
        def part(i):
            with next((D.parents[1]/'study/opening/probes').glob(f'S{i}_*.csv')).open(encoding='utf-8-sig',newline='') as f:
                return list(csv.DictReader(f))
        rows,attempts,moves=[part(i) for i in (79,80,81)]
    assert len({t['key'] for t in rows})==len(rows)
    assert {v['key'] for v in attempts+moves}<={q['key'] for q in rows}
    cs=by(attempts,'key');observations=by(moves,'key')
    settings=list(designs(read(78)))
    assert {q['layout'] for q in rows}<={d['layout'] for d,z in settings}
    assert len({q['overlay_sha256'] for q in rows})==1
    outputs={}
    for d,menu in settings:
        loc=d['layout']
        block=verify_group(d,menu,[q for q in rows if q['layout']==loc],cs,observations,complete)
        if block:outputs[loc]=block
    def totals(g,k):return sum(int(z[g][k]) for z in outputs.values())
    if complete:assert len(outputs)==8
    metrics={g:[totals(g,k) for k in ('G','A','batches','within_360_16','planned')] for g in rules}
    print('Held-out layouts',len(outputs),'totals G, A, blocks, fits, selected',metrics)
    return outputs,metrics,earlier
if __name__=='__main__':main('--partial' not in sys.argv)


