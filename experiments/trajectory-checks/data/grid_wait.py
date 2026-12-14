"""Local clock sensitivity from matched end-of-campaign searches on Grid.
No model, simulation, additional package or hardware is involved. The default
charges all measured elapsed search time as a conditional pause. Use --fraction
to charge a common fraction in [0,1]. Use --process for a CPU-time sensitivity.
"""
from pathlib import Path
from collections import defaultdict
import csv,hashlib,json,math,sys,shutil,argparse,re
from datetime import datetime
from budget import read
import pauses
D=Path(__file__).resolve().parent
F='S100_final_search_times.csv'
if not __debug__:raise RuntimeError('Run with Python assertions enabled.')
def digest(v):
    return hashlib.sha256(json.dumps(v,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
TRACK='grid_trace.txt'
def source_records(file,rows):
    # A compact extraction. Do not distribute absolute paths, meshes or full poses.
    root=Path(file).resolve().parent
    out=[]
    library={}
    for row in rows:
        j=int(row['pair']);branch=row['case'][-2];group=row['group']
        p=root/('pair_'+str(j))
        assert group in ['CHAR-03','CHAR-03.1','CHAR-03.2'] and branch in 'LP'
        raw=json.loads((p/f'{j}_{branch}_{group}.json').read_bytes())
        assert {k:str(v) for k,v in raw['row'].items()}==dict(row)
        assert digest(raw['trajectory'])==row['selected_sha256']
        assert digest(raw['rejected'])==row['rejected_sha256']
        if (j,branch) not in library:
            loc=p/('cache_'+branch)
            found={}
            for f in loc.rglob('*.json'):
                assert f.name not in found
                buf=json.loads(f.read_bytes())
                found[f.name]=(buf['dense_preflight_sha256'],buf['status'])
            library[j,branch]=found
        cache=library[j,branch]
        recorded=[(x[0],x[1]['dense_preflight_sha256']) for x in raw['seed_failures']]
        assert recorded==[(fn,h) for _,h,t,hit,fn in raw['checks'] if t=='failed' and not hit]
        for _,h,t,hit,fn in raw['checks']:
            if t=='passed' or hit:
                assert cache[fn]==(h,t)
            else:
                assert fn not in cache
        if j>=7:assert cache==library[1,branch]
        out.append(dict(pair=j,case=row['case'],group=group,
                        lookups=[z[:2] for z in raw['offered']],
                        checks=[z[:4] for z in raw['checks']],computed=raw['computed'],
                        rejected=raw['rejected']))
    return out

def write_trace(filename,dest):
    with Path(filename).open(encoding='utf-8-sig',newline='') as f:
        observed=source_records(filename,list(csv.DictReader(f)))
    out=''.join(json.dumps(t,ensure_ascii=False,separators=(',',':'))+'\n' for t in observed)
    if dest.exists():
        assert dest.read_text(encoding='utf8')==out,'An existing trace differs. Use a new reproduction workspace.'
    else:
        with dest.open('x',encoding='utf8',newline='') as f:f.write(out)
    return dest

def check_sequences(rows,seqs,accepted):
    statuses={}
    misses=defaultdict(list)
    for x,q in zip(rows,seqs,strict=True):
        i=int(x['pair']);c=x['case'];g=x['group']
        assert (q['pair'],q['case'],q['group'])==(i,c,g)
        asks=q['lookups'];checks=q['checks']
        assert len(asks)==int(x['lookups']) and sum(t for h,t in asks)==int(x['lookup_hits'])
        assert len(checks)==int(x['A']) and sum(t for s,h,a,t in checks)==int(x['reused'])
        assert all(re.fullmatch('[a-f0-9]{64}',h) and t in (0,1) for h,t in asks)
        choices=iter(asks)
        assert all([h,t] in choices for s,h,a,t in checks)
        assert digest([v[:3] for v in checks])==x['checks_sha256']
        assert digest(q['rejected'])==x['rejected_sha256']
        assert len(q['rejected'])==int(x['n_rejected'])
        assert [r[0] for r in q['rejected']]==list(range(1,int(x['n_rejected'])+1))
        assert q['computed']==[a for s,h,a,t in checks if not t]
        assert len(q['computed'])==int(x['computed'])
        for step,h,a,t in checks:
            assert a in ('passed','failed') and statuses.setdefault(h,a)==a
            if not t:misses[i,c].append((h,a))
            if x['cache']=='primed':assert t
            if x['cache']=='passes':assert bool(t)==(a=='passed')
        # The selected candidate must be the passing suffix of the consumed list.
        picked=accepted[c,g]
        if picked:
            assert [[s,h,a] for s,h,a,t in checks[-len(picked):]]==[[s,h,'passed'] for s,h,_ in picked]
    for c in ['grid-B2-L0','grid-B2-P0']:
        first=misses[1,c]
        assert len(first)==(51 if c.endswith('L0') else 55)
        assert len({h for h,a in first if a=='passed'})==(49 if c.endswith('L0') else 51)
        assert sum(a=='failed' for h,a in first)==(2 if c.endswith('L0') else 4)
        assert misses[6,c]==first
        assert all(not misses[j,c] for j in (2,3,4,5))
        for j in range(7,11):
            assert misses[j,c]==[u for u in first if u[1]=='failed']
    assert sum(a=='failed' for a in statuses.values())==1

def verify(filename=None):
    if filename:
        with Path(filename).open(encoding='utf-8-sig',newline='') as f:rows=list(csv.DictReader(f))
    else:rows=read(100)
    reference=defaultdict(list)
    trials=['grid-B2-L0','grid-B2-P0']
    for z in read(37):
        if z['case'] in trials and z['batch_root']=='CHAR-03':reference[z['case']].append(z)
    assert list(map(len,[reference[c] for c in trials]))==[3,1]
    expect={};accepted={};base_id=reference[trials[0]][0]['inputs']
    paths=read(34)
    for c in trials:
        v=reference[c];root=v[0]['group']
        assert root=='CHAR-03' and v[0]['revision']=='268'
        for i,z in enumerate(v):
            end=int(v[i+1]['event']) if i+1<len(v) else 10**9
            planned=[[p['step'],p['preflight_sha256'],float(p['duration_s'])] for p in paths
                     if p['case']==c and int(z['event'])<int(p['seq'])<=end]
            assert int(z['selected'])==int(bool(planned))
            accepted[c,z['group']]=planned
            expect[c,z['group']]=dict(source_event=z['event'],inputs=base_id if not i else z['inputs'],
                                     reference_inputs=z['inputs'],result=z['outcome'],G=z['G'],C=z['C'],lookups=z['lookups'],
                                     paths=str(len(planned)),selected_sha256=digest(planned))
    assert len(expect)==4
    assert expect[trials[1],'CHAR-03']['paths']=='45'
    assert sum(int(p['paths']) for k,p in expect.items() if k[0]==trials[0])==49
    by=defaultdict(dict);identity={};sequence=[]
    for x in rows:
        j=int(x['pair']);c=x['case'];g=x['group']
        ord0={1:'LP',2:'PL',3:'LP',4:'LP',5:'PL',6:'PL',7:'PL',8:'LP',9:'LP',10:'PL'}[j]
        assert c in trials and x['order']==ord0 and ord0[int(x['position'])-1]==c[-2]
        assert x['cache']==('empty' if j in (1,6) else ('primed' if j<7 else 'passes'))
        slot=c,g
        assert slot not in by[j] and slot in expect
        for a,v in expect[slot].items():assert x[a]==v,(slot,a,x[a],v)
        for a in ('inputs','reference_inputs','checks_sha256','rejected_sha256','selected_sha256'):
            assert re.fullmatch('[0-9a-f]{64}',x[a])
        assert datetime.fromisoformat(x['end'])>=datetime.fromisoformat(x['start'])
        assert min(int(x[k]) for k in ('elapsed_ns','cpu_ns'))>0
        assert int(x['C'])==int(x['n_rejected'])+1
        assert int(x['paths'])<=int(x['A'])<=int(x['lookups'])
        assert 0<=int(x['reused'])<=int(x['lookup_hits'])<=int(x['lookups'])
        assert int(x['A'])==int(x['computed'])+int(x['reused'])
        assert int(x['A'])>0 and int(x['computed'])>=0
        if x['cache']=='primed':assert int(x['computed'])==0
        elif g=='CHAR-03':assert int(x['computed'])>0
        same=tuple(x[k] for k in ('A','checks_sha256','rejected_sha256','n_rejected','selected_sha256'))
        assert identity.setdefault(slot,same)==same
        by[j][slot]=x
        sequence.append((j,c,g))
    assert sorted(by)==list(range(1,11))
    if filename:seqs=source_records(filename,rows)
    else:seqs=[json.loads(l) for l in (D/TRACK).read_text(encoding='utf8').splitlines()]
    check_sequences(rows,seqs,accepted)
    assert all(set(b)==set(expect) for b in by.values())
    wanted=[]
    for j in sorted(by):
        for k in next(iter(by[j].values()))['order']:
            c='grid-B2-'+k+'0'
            wanted.extend((j,c,t['group']) for t in reference[c])
    assert sequence==wanted
    # For these searches the first attempt's count of nine is the eight complete
    # rejections followed by one unfinished proposal. The remaining counts each
    # include an accepted proposal.
    return by
def calculate(fraction=1.0,process=False,filename=None):
    assert math.isfinite(fraction) and 0<=fraction<=1
    by=verify(filename)
    trace=pauses.data()
    base=pauses.contrasts(trace=trace)
    result=[]
    for j,v in sorted(by.items()):
        key='cpu_ns' if process else 'elapsed_ns'
        def sec(k,g='CHAR-03'):return int(v['grid-B2-'+k+'0',g][key])/1e9
        left=sec('L');one=sec('L','CHAR-03.1');last=sec('L','CHAR-03.2');all3=sec('P')
        first=left+one
        d=pauses.contrasts(fraction*first,fraction*last,fraction*all3,trace=trace)
        # Direct construction from each individual parent event, independent
        # of the auxiliary difference formula in pauses.py.
        L,P=trace
        for k in ('S07','S08','S09','finish'):
            for loc in (L,P):
                assert loc[0]<loc[2]
            l=(L[2] if k=='finish' else L[1][k][1])+fraction*(first+(last if k in ('S09','finish') else 0.))
            p=(P[2] if k=='finish' else P[1][k][1])+fraction*all3
            assert abs(p-l-d[k])<1e-7,(j,k,p-l,d[k])
        top=next(iter(v.values()))
        res=dict(pair=j,cache=top['cache'],order=top['order'],refused=left,child=one,first=first,second=last,intact=all3,
                 advantage=first-all3,**d)
        for k in ('S07','S08','S09','finish'):
            coeff=first-all3+(last if k in ('S09','finish') else 0.)
            f=base[k]/coeff if coeff else math.inf
            res['equal_'+k]=f if 0<=f<=1 else None
            if 0<=f<=1:assert abs(pauses.contrasts(f*first,f*last,f*all3,trace=trace)[k])<1e-7
        result.append(res)
    return result
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--fraction',type=float,default=1.)
    p.add_argument('--process',action='store_true')
    p.add_argument('--json',action='store_true')
    p.add_argument('--install',type=Path,help='Only for a fresh staged reproduction. Verify and copy a new timing file to S100.')
    a=p.parse_args()
    if not 0<=a.fraction<=1:p.error('Use a finite fraction from zero to one.')
    if a.install:
        if not (D.parents[1]/'REPRODUCTION_WORKSPACE.txt').is_file():p.error('Only available in a fresh staged study.')
        if (D/F).exists():p.error('S100 already present.')
        calculate(filename=a.install)
        write_trace(a.install,D/TRACK)
        with a.install.open('rb') as src,(D/F).open('xb') as dst:shutil.copyfileobj(src,dst)
    results=calculate(a.fraction,a.process)
    if a.json:print(json.dumps(results,allow_nan=False,indent=2));return
    print('Fixed Grid suffix. P0 minus L0, in seconds. Fraction',a.fraction,'of',('process' if a.process else 'elapsed'),'time')
    print('Pair,cache,order,L_first,L_second,P_all,S07,S08,S09,finish,equal_S07,equal_S08')
    for r in results:
        print(','.join(map(str,[r['pair'],r['cache'],r['order']]+['' if r[k] is None else '%.6f'%r[k]
              for k in ('first','second','intact','S07','S08','S09','finish','equal_S07','equal_S08')])))
    print('equal columns give tie fractions in [0,1]. Blank means no isolated crossing in this interval.')
    print('Durations are local planning observations. Shifted sample times are conditional calculations.')
if __name__=='__main__':main()

