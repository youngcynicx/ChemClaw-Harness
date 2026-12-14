"""Offline checks for a targeted geometry sensitivity test. Python >=3.10, no dependencies.
Cylinder distances at parallel poses and lower bounds at arbitrary orientations are distinct.
"""
from pathlib import Path
from collections import defaultdict,Counter
import csv,math,statistics,sys
from geometry import distance,signed
from budget import read
D=Path(__file__).resolve().parent
if not __debug__:raise RuntimeError('Do not disable assertions')
def val(r,*keys):return [float(r[k]) for k in keys]
def dot(a,b):return sum(x*y for x,y in zip(a,b))
def norm(a):return math.sqrt(dot(a,a))
def cross(a,b):return (a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0])
def radial(d,a):
    q=dot(d,a)
    return [x-q*y for x,y in zip(d,a)]
def lower(r,dims):
    d=val(r,'dx_mm','dy_mm','dz_mm')
    a=val(r,'ax','ay','az');b=val(r,'bx','by','bz')
    assert abs(norm(a)-1)<1e-11 and abs(norm(b)-1)<1e-11
    candidates=(d,a,b,radial(d,a),radial(d,b),cross(a,b))
    best=-math.inf
    for v in candidates:
        z=norm(v)
        if z<=1e-8:continue
        u=[x/z for x in v]
        value=abs(dot(u,d))
        for i,axis in enumerate((a,b)):
            value-=abs(dot(axis,u))*dims[2*i+1]+norm(cross(axis,u))*dims[2*i]
        best=max(best,value)
    return best
def keyed(n,keys):
    d={}
    for r in read(n):
        k=tuple(r[key] for key in keys)
        assert k not in d
        d[k]=r
    return d
def test():
    # With coincident centers and parallel axes only the axial direction survives.
    for d,expected in [((0,0,25),5),((6,0,0),2),((4,0,20),0),((0,0,0),-20)]:
        r=dict(zip(('dx_mm','dy_mm','dz_mm','ax','ay','az','bx','by','bz'),d+(0,0,1,0,0,1)))
        assert abs(lower(r,[2,10,2,10])-expected)<1e-10
    r=dict(dx_mm=8,dy_mm=0,dz_mm=0,ax=0,ay=0,az=1,bx=1,by=0,bz=0)
    assert abs(lower(r,[2,2,1,3])-3)<1e-10
def menu():
    accepted={r['candidate']:r for r in read(41) if r['gate']=='P' and r['accepted']=='1'}
    info=keyed(47,('candidate','density_factor'))
    assert set(info)=={(k,f) for k in accepted for f in ['1','2']}
    samples=defaultdict(list)
    for r in read(48):
        k=r['candidate'],r['density_factor']
        assert int(r['ordinal'])==1+len(samples[k])
        samples[k].append((signed(*distance(r)),float(r['t_s']),r['phase']))
    for (j,f),a in sorted(info.items(),key=lambda t:(int(t[0][0]),t[0][1])):
        m,t,p=min(samples[j,f])
        assert int(a['first_16'])==int(int(j)<=16)
        assert a['accepted_chain']==accepted[j]['accepted_sha256'] and a['dock_M03']=='D'+accepted[j]['layout_M01_to_M05'][2]
        assert len(samples[j,f])==int(a['parallel_samples'])
        assert abs(m-float(a['minimum_signed_mm']))<1e-8 and abs(t-float(a['minimum_s']))<1e-8 and p==a['phase']
        assert (m>=.1)==(a['at_least_0p1_mm']=='1')
        if f=='1':print('Parallel samples, candidate',j,'minimum (mm)',round(m,6),'motion (s)',round(float(a['total_motion_s']),3))
    return info
def certificate():
    test()
    info=keyed(52,('test','density_factor'))
    total=0;points=defaultdict(list)
    with next(D.glob('S53_*.csv')).open(encoding='utf-8-sig',newline='') as stream:
        for r in csv.DictReader(stream):
            k=r['test'],r['density_factor']
            s=info[k]
            dims=val(s,'radius_A_mm','half_A_mm','radius_B_mm','half_B_mm')
            assert int(r['ordinal'])==len(points[k])+1
            points[k].append((lower(r,dims),float(r['t_s']),r['phase']))
    assert info.keys()==points.keys()
    for k,a in sorted(info.items()):
        m,t,p=min(points[k]);total+=len(points[k])
        assert len(points[k])==int(a['base'])+int(a['extra'])
        assert abs(m-float(a['minimum_bound_mm']))<1e-7
        assert any(abs(v-m)<1e-7 and abs(tm-float(a['time_s']))<1e-8 and ph==a['phase'] for v,tm,ph in points[k])
        assert int(a['below_0p1'])==sum(v<.10 for v,_,_ in points[k]) and (m>=.1)==(a['at_least_0p1']=='1')
        assert info[k[0],'1']['trace']==a['trace']
        print('All-orientation support, candidate',a['candidate'],'density',k[1],'minimum lower bound (mm)',round(m,6),'below +0.1',a['below_0p1'])
    print('All-orientation sample count',total)
    return info
def dense():
    r=read(40);p=[x for x in read(14) if x['case']=='split-B1-P-3-360-16']
    assert len(r)==len(p)==377 and len({x['evaluator'] for x in r})==1
    for a,b in zip(r,p,strict=True):
        assert all(a[k]==b[k] for k in ['case','run_id','index','seq','step','kind','frames_sha256'])
        assert a['base_samples']==b['frames'] and int(a['verified_fk'])<=int(a['base_samples'])
        assert val(a,'joint_deg','jaw_mm','object_mm')==[.1875,.0625,.25]
        assert int(a['nominal_extra'])<=int(a['dense_extra'])
        assert len(a['verdict_sha256'])==64
        if a['status']=='passed':assert a['illegal_pairs']==a['unresolved_pairs']=='0' and a['issue_counts']=='{}'
    print('Complete applied-path audit',dict(Counter(x['status'] for x in r)),
          {k:sum(int(x[k]) for x in r) for k in ('base_samples','nominal_extra','dense_extra','verified_fk')})
    return r
def main():
    m=menu();d=dense();c=certificate()
    for a in c.values():
        assert a['evaluator']==d[0]['evaluator']
        if (a['candidate'],a['density_factor']) in m:
            match=m[a['candidate'],a['density_factor']]
            assert match['trace']==a['trace']
            assert float(a['minimum_bound_mm'])<=float(match['minimum_signed_mm'])+1e-7
    return c
if __name__=='__main__':main()

