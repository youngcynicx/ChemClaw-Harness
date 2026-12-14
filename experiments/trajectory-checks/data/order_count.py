"""Exact order sensitivity of a frozen candidate menu. Requires only Python 3.10+.
Counts orderings. It makes no stochastic model of the device or of the actual planner.
For each successful item v, choose k rejected items preceding it, with sum cost s.
There are k! arrangements of that prefix and (N-k-1)! of the unconstrained remainder.
"""
import itertools,math,collections,csv,sys,random
from pathlib import Path
from budget import read
D=Path(__file__).resolve().parent
def count(items,G,C):
    N=len(items)
    assert 0<C<=N and G>=0
    bad=[g for g,ok in items if not ok];good=collections.Counter(g for g,ok in items if ok)
    # dp[k][s] = number of labelled subsets of k rejected candidates of total cost s
    dp=[collections.Counter() for k in range(C)]
    dp[0][0]=1
    for cost in bad:
        for k in reversed(range(1,C)):
            for s,num in dp[k-1].items():
                if s+cost<=G:dp[k][s+cost]+=num
    total=math.factorial(N)
    solved=sum(mult*cnt*math.factorial(k)*math.factorial(N-k-1)
               for g,mult in good.items() for k,bucket in enumerate(dp) for s,cnt in bucket.items() if s+g<=G)
    exposed=total-(math.perm(len(bad),C)*math.factorial(N-C) if len(bad)>=C else 0)
    assert 0<=solved<=exposed<=total
    return solved,exposed,total
def brute():
    rng=random.Random(714)
    examples=[[(1,0),(1,0),(1,1)],[(0,0),(1,0),(3,1),(3,1)],[(1,0),(1,0)],[(1,1),(1,1)]]
    for i in range(12):examples.append([(rng.randrange(1,6),rng.randrange(2)) for _ in range(rng.randrange(3,8))])
    tests=0
    for items in examples:
        for C in {1,len(items),max(len(items)-2,1)}:
            for G in [0,1,4,7,100]:
                a=b=0
                for order in itertools.permutations(range(len(items))):
                    cost=0
                    for i in order[:C]:
                        cost+=items[i][0]
                        if items[i][1]:
                            b+=1;a+=cost<=G;break
                assert (a,b,math.factorial(len(items)))==count(items,G,C)
                tests+=1
    print('Order-count checks against direct enumeration',tests)
def derive():
    data=read(41)
    keyed={(q['gate'],int(q['candidate'])):q for q in data}
    assert len(data)==len(keyed)==88
    for i in range(1,45):
        a,b=keyed['L',i],keyed['P',i]
        assert all(a[k]==b[k] for k in ('candidate','moves','layout_M01_to_M05','travel_mm','accepted','accepted_sha256'))
        assert int(a['G'])>=int(b['G'])
    for x in read(42):
        order=[int(n) for n in x['ranked_ids'].split()]
        assert sorted(order)==list(range(1,45))
        g=c=0;sel=''
        for j in order[:16]:
            r=keyed[x['gate'],j];c+=1;g+=int(r['G'])
            if g>360:g=360;break
            if int(r['accepted']):
                assert x['selected_sha256']==r['accepted_sha256']
                sel=str(j);break
        assert (g,c,sel)==(int(x['G']),int(x['C']),x['accepted_candidate'])
    out=[]
    for N in [16,44]:
        for gate in 'LP':
            items=[(int(keyed[gate,i]['G']),int(keyed[gate,i]['accepted'])) for i in range(1,N+1)]
            for bound in (90,105,180,270,360,540,720,813,1080):
                a,u,t=count(items,bound,16)
                out.append(dict(N=N,gate=gate,G_limit=bound,C_limit=16,eligible=sum(k for g,k in items),success_orders=a,
                                over_G_despite_exposure=u-a,no_eligible_in_first_C=t-u,all_orders=t,exposed_orders=u,
                                fraction=a/t,exposure_ceiling=u/t,conditional_fraction=a/u if u else ''))
    return out
def main(write=False):
    brute()
    rows=derive()
    if write:
        with (D/'S43_order_counts.csv').open('w',encoding='utf8',newline='') as f:
            w=csv.DictWriter(f,fieldnames=rows[0].keys())
            w.writeheader();w.writerows(rows)
    for a,b in zip(rows,read(43),strict=True):
        for k in a:assert str(a[k])==b[k],(k,a[k],b[k])
        if a['G_limit']==360:
            print('N',a['N'],a['gate'],'eligible',a['eligible'],'order fraction',round(a['fraction'],6),
                  'ceiling',round(a['exposure_ceiling'],6))
if __name__=='__main__':main('--write' in sys.argv)

