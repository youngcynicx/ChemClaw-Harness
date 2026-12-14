"""Reconstruct fixed check positions. Count actual decisions separately from wall time.
Inputs S18-S20, S44, S45. Outputs S64 (exact optimization), S65 (Split-derived schedule).
Mode --write rebuilds both CSVs. The default only compares. Standard Python 3.10+.
"""
import sys,csv,math,itertools,hashlib,json,random,collections
from pathlib import Path
from budget import read
from cadence_replay import by,recover_inputs,simulate
D=Path(__file__).resolve().parent
if not __debug__:raise RuntimeError('Run with assertions enabled')
# Each event tuple is (relocations, length, failed generation index, first failed check index, pose counts).
def sparse_positions(examples):
    return tuple(sorted({j for m,n,f,j,z in examples if f!=0 and j and j<n}))
def replay(cuts,ex):
    """Independent sequential interpretation. Final boundary is implicit."""
    m,n,f,bad,poses=ex
    if f==0:return (0,0,0,0,0,'distance')
    audited=blocks=offered=0
    ends=set(cuts)
    for t in range(1,n+1):
        if t==f:return (t,audited,blocks,offered,sum(poses[:audited]),'generation')
        if t!=n and t not in ends:continue
        blocks+=1;offered+=t-audited
        for k in range(audited+1,t+1):
            if k==bad:return (t,k,blocks,offered,sum(poses[:k]),'audit')
            audited+=1
    return (n,n,blocks,offered,sum(poses),'selected')
def aggregate(cuts,examples):
    return tuple(map(sum,zip(*(replay(cuts,v)[:5] for v in examples))))
def edge(inputs,i,k):
    """Costs after a successful prefix through i, ending at k or earlier within a shorter candidate."""
    g=a=b=0
    for (n,f,j),w in inputs.items():
        if f==0 or min(n,f,j)<=i:continue
        t=min(k,n)
        g+=w*(min(f,t)-i)
        if f>t:
            b+=w
            a+=w*(min(t,j)-i)
    return g,a,b
def optimum(examples,nmax=67):
    """Shortest path at each block allowance. Costs are tuples of integer sums.
    For a fixed number of arcs, compare G, A, blocks and the sorted cut list.
    Across path lengths, prefer fewer cuts before the last lexicographic tie-break.
    """
    freq=collections.Counter((n,f if f is not None else n+1,j or n+1) for m,n,f,j,_ in examples)
    edge_cost={(i,k):edge(freq,i,k) for k in range(1,nmax+1) for i in range(k)}
    prev={0:(0,0,0,())};best=None
    for quota in range(1,nmax+1):
        cur={}
        for k in range(quota,nmax+1):
            labels=[]
            for i,old in prev.items():
                if i>=k:continue
                g,a,b=edge_cost[i,k]
                labels.append((old[0]+g,old[1]+a,old[2]+b,old[3]+(k,)))
            cur[k]=min(labels)
        prev=cur
        g,a,b,route=cur[nmax];cuts=route[:-1]
        option=(g,a,b,len(cuts),cuts)
        best=option if best is None else min(best,option)
        yield best
def brute_test():
    """Use all subsets of positions on synthetic cases, including failures inside incomplete blocks."""
    rng=random.Random(149)
    trials=0
    for n in range(2,10):
        for z in range(5):
            cases=[]
            for i in range(9):
                length=rng.randint(1,n)
                f=rng.choice([0,None,*range(1,length+1)])
                reachable=f-1 if f else length
                j=rng.choice([None,*range(1,reachable+1)]) if f!=0 else None
                cases.append((0,length,f,j,[1]*(j or reachable)))
            scores=[]
            for k in range(n):
                for q in itertools.combinations(range(1,n),k):
                    scores.append((*aggregate(q,cases)[:3],len(q),q))
            for b,opt in enumerate(optimum(cases,n),1):
                assert opt==min(s for s in scores if s[3]<b)
                trials+=1
            need=set(sparse_positions(cases))
            minimum=min(s[0] for s in scores)
            assert all((s[0]==minimum)==need.issubset(s[4]) for s in scores)
    print('Small exhaustive cut-set comparisons',trials)
def examples_from_records():
    source={r['key']:r for r in read(18) if r['series'] in ('main','alt') and r['width']=='3' and r['gate'] in ('L','E')}
    assert len(source)==68
    traces=by([r for r in read(19) if r['key'] in source],'key')
    checks=collections.defaultdict(list)
    for a in read(20):
        if a['key'] in source and source[a['key']]['gate']=='E':checks[a['key'],a['C']].append(a)
    tests={}
    for loc,settings in sorted(by(read(44),'layout').items()):
        x=f'main-{loc}-B1-3-L';y=f'alt-{loc}-B1-3-E'
        assert source[x]['initial']==source[y]['initial']=='passed'
        assert source[x]['planned']==source[y]['planned']=='1'
        assert source[x]['prefix_sha256']==source[y]['prefix_sha256']
        tests[loc]=[recover_inputs(a,b,checks[y,b['C']],int(settings[0]['operations'])) for a,b in zip(traces[x],traces[y],strict=True)]
    return tests
def show(x):return ' '.join(map(str,x))
def solve(tests):
    all_ex=[v for l in sorted(tests) for v in tests[l]]
    front=[];transfer=[]
    split=tests['split']
    frozen=sparse_positions(split)
    assert frozen==(1,2,3)
    for name,inputs in [('split',split),('all34',all_ex)]:
        jset=sparse_positions(inputs)
        lower=sum(simulate('E',c)[0] for c in inputs)
        assert aggregate(jset,inputs)[0]==lower
        for k in jset:assert aggregate(set(jset)-{k},inputs)[0]>lower
        for cap,(g,a,b,count,cuts) in enumerate(optimum(inputs),1):
            assert count<cap and aggregate(cuts,inputs)[:3]==(g,a,b)
            assert (g==lower)==(cap>len(jset))
            if cap<=len(jset)+1:print(name,'at most',cap,'blocks per candidate',g,a,b,cuts)
            front.append(dict(cohort=name,candidates=len(inputs),max_blocks=cap,positions=show(cuts),
                              G=g,A=a,blocks=b,E_G=lower,necessary_for_E=show(jset)))
    def summary(loc,cases):
        out=aggregate(frozen,cases)
        g,a,b,offered,poses=out
        e,f,p=(tuple(map(sum,zip(*(simulate(rule,x)[:5] for x in cases)))) for rule in ['E','F3','P'])
        for x in cases:
            assert replay((),x)==simulate('L',x)
            assert replay(range(1,67),x)==simulate('E',x)
            assert replay((3,),x)==simulate('F3',x)
        assert (g==e[0])==set(sparse_positions(cases)).issubset(frozen)
        assert g>=e[0] and b<=e[2] and g<=f[0]
        return dict(layout=loc,C=len(cases),frozen=show(frozen),first_bad=show(sparse_positions(cases)),S_G=g,S_A=a,
                    S_blocks=b,S_offered=offered,S_poses=poses,S_within360=int(g<=360),E_G=e[0],E_A=e[1],E_blocks=e[2],
                    F3_G=f[0],F3_A=f[1],F3_blocks=f[2],P_G=p[0],P_A=p[1],P_blocks=p[2],gap_G=g-e[0])
    for loc,cases in sorted(tests.items()):transfer.append(summary(loc,cases))
    print('Reconstructed S vs E, counts of differences in G',dict(collections.Counter(t['gap_G'] for t in transfer)))
    for r in read(45):
        if r['rule'] not in ('E','P','F3'):continue
        t=next(x for x in transfer if x['layout']==r['layout'])
        assert all(t[r['rule']+'_'+k]==int(r[k]) for k in ('G','A','blocks'))
    return front,transfer
def main(write=False):
    brute_test()
    for table,path,i in zip(solve(examples_from_records()),['S64_position_frontier','S65_reconstructed'],[64,65]):
        if write:
            with (D/(path+'.csv')).open('w',encoding='utf8',newline='') as f:
                cw=csv.DictWriter(f,fieldnames=table[0].keys());cw.writeheader();cw.writerows(table)
        for a,b in zip(table,read(i),strict=True):assert {k:str(v) for k,v in a.items()}==b
if __name__=='__main__':main('--write' in sys.argv)

