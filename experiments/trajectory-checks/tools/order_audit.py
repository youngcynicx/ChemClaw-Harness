"""Independent check of Figure 3c and the conditional generation bound in Section 3.4.

The placements are labelled. Grouping by the cost of a rejection is only a way to
count how many labelled subsets have the same size and sum. This is a retrospective
deduction from S41, not a search, random sampling scheme or new simulator run.
"""
from collections import Counter
from pathlib import Path
from math import factorial, comb
import json, sys
D=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(D/'data'))
from budget import read
def records():
    pairs={(q['gate'],int(q['candidate'])):q for q in read(41)}
    assert len(pairs)==88
    data=[]
    for i in range(1,45):
        l,p=pairs['L',i],pairs['P',i]
        for col in ('candidate','moves','layout_M01_to_M05','travel_mm','accepted','accepted_sha256'):
            assert l[col]==p[col]
        a,b,ok=int(l['G']),int(p['G']),int(l['accepted'])
        assert a>=b>0 and (not ok or a==b)
        data.append([a,b,ok])
    assert [i for i,e in enumerate(data,1) if e[2]]==[13,15,33,35]
    return data
def bound(data,j,n,c):
    assert 1<=c<=min(n,16) and n in (16,44)
    rejected=sorted(((e[j],i) for i,e in enumerate(data[:n],1) if not e[2]),reverse=True)
    passing=sorted(((e[j],i) for i,e in enumerate(data[:n],1) if e[2]),reverse=True)
    first=rejected[:c-1];last=passing[0]
    # The bound is attained by putting exactly these rejections first.
    pre=sum(a for a,i in first)
    prefix=[i for a,i in first+[last]]
    full=prefix+[i for i in range(1,n+1) if i not in prefix]
    assert sorted(full)==list(range(1,n+1)) and len(prefix)<=c
    assert not any(data[i-1][2] for i in prefix[:-1]) and data[prefix[-1]-1][2]
    assert sum(data[i-1][j] for i in prefix)==pre+last[0]
    return dict(prior=pre,success=last[0],tight=pre+last[0],witness=prefix)
def hist(data,j,n):
    # Expand each cost class once. Choose r of its m labelled rejections in C(m,r) ways.
    # Each class multiplies a bivariate polynomial by (1 + x y^cost)^m.
    groups=Counter(e[j] for e in data[:n] if not e[2])
    passing=Counter(e[j] for e in data[:n] if e[2])
    terms={(0,0):1}
    for cost,m in groups.items():
        new=Counter()
        for (k,s),v in terms.items():
            for r in range(1+min(15-k,m)):
                new[k+r,s+r*cost]+=v*comb(m,r)
        terms=new
    def row():
        for (k,s),v in terms.items():
            for g,h in passing.items():
                yield k+1,s+g,v*h*factorial(k)*factorial(n-k-1)
    totals=Counter()
    for c,b,v in row():totals[c,b]+=v
    return totals
def check():
    from order_count import count
    data=records()
    s43=read(43)
    answer={'source':'S41, S43','orders':{},'records':0,'tightness_checks':0,'capacity_checks':0}
    for n in (16,44):
        for j,gate in enumerate('LP'):
            exact=hist(data,j,n)
            items=[(v[j],v[2]) for v in data[:n]]
            verified=[]
            for c in range(1,17):
                info=bound(data,j,n,c)
                cap=info['tight']
                assert max(b for k,b in exact if k<=c)==cap
                exposed=sum(v for (k,b),v in exact.items() if k<=c)
                all_n=factorial(n);fail=n-sum(t[1] for t in items)
                no_good=(comb(fail,c)*factorial(c)*factorial(n-c)) if c<=fail else 0
                assert exposed+no_good==all_n
                for g in (cap-1,cap,360):
                    got=sum(v for (k,b),v in exact.items() if k<=c and b<=g)
                    assert count(items,g,c)==(got,exposed,all_n)
                    assert (got==exposed)==(g>=cap)
                    if g==360:answer['capacity_checks']+=1
                    else:answer['tightness_checks']+=1
                verified.append(dict(C=c,**info))
            assert len(verified)==16
            answer['orders'][str(n)+gate]=verified
            for r in s43:
                if int(r['N'])!=n or r['gate']!=gate:continue
                g,c=int(r['G_limit']),int(r['C_limit'])
                assert c==16
                ok=sum(v for (k,b),v in exact.items() if k<=c and b<=g)
                assert [ok,exposed-ok,no_good,exposed,all_n]==[int(r[key]) for key in
                    ('success_orders','over_G_despite_exposure','no_eligible_in_first_C','exposed_orders','all_orders')]
                answer['records']+=1
    assert answer['records']==len(s43)==36 and answer['tightness_checks']==128 and answer['capacity_checks']==64
    assert [answer['orders'][k][-1]['tight'] for k in ('16L','16P','44L','44P')]==[945,113,1067,142]
    return answer
def paragraph():
    d=records();l,p=[bound(d,j,44,16) for j in range(2)]
    assert (l['prior'],p['prior'],l['success'],p['success'])==(1000,75,67,67)
    r={(int(v['N']),v['gate']):v for v in read(43) if int(v['C_limit'])==16 and int(v['G_limit'])==360}
    def pct(n,g,field='fraction'):return f"{100*float(r[n,g][field]):.2f}".removesuffix('.00')+'%'
    assert r[44,'P']['exposed_orders']==r[44,'P']['success_orders']
    return (f"With 360 calls, P found a plan in {pct(44,'P')} of all permutations of the 44 proposals and L in {pct(44,'L')} (Figure 3c). "
            f"P succeeded whenever a passing placement occurred among the first 16. "
            f"Even if the 15 costliest rejections preceded the costliest success, P needed only {p['prior']} + {p['success']} = {p['tight']} calls. "
            f"The corresponding maximum for L was {l['prior']} + {l['success']} = {l['tight']}. "
            f"Permuting only the original first 16 proposals gave {pct(16,'P')} for P and {pct(16,'L')} for L.")
if __name__=='__main__':
    if not __debug__:raise RuntimeError('Enable assertions.')
    r=check()
    print(paragraph())
    print(r['records'],'counts matched,',r['tightness_checks'],'tightness checks,',r['capacity_checks'],'at 360.')
