"""Standard-library recalculation of signed two-cylinder separation from S29.
No simulator required. Increasing the *sum* of axial half-lengths uses the same poses.
This diagnostic does not regenerate motions or change other contact tests.
"""
from pathlib import Path
from collections import defaultdict
from math import sqrt,hypot,dist,isclose
import csv,sys
D=Path(__file__).resolve().parent
def load(n):
    with next(D.glob(f'S{n:02d}_*.csv')).open(encoding='utf-8-sig',newline='') as f:return list(csv.DictReader(f))
def distance(r):
    v=[float(r['a_'+k])-float(r['b_'+k]) for k in 'xyz']
    n=[float(r['axis_'+k]) for k in 'xyz']
    assert 1-1.1e-13<=float(r['axial_cosine'])<=1+1.1e-13
    assert abs(sum(x*x for x in n)-1)<1e-10
    z=sum(x*y for x,y in zip(v,n))
    rho=dist(v,[z*y for y in n])
    radial=rho-float(r['radius_a_mm'])-float(r['radius_b_mm'])
    axial=abs(z)-float(r['half_a_mm'])-float(r['half_b_mm'])
    return radial,axial
def signed(r,z):return hypot(max(r,0),max(z,0)) if max(r,z)>0 else max(r,z)
def build():
    measured=load(29)
    known={(r['candidate'],r['density_factor']):r for r in load(11) if r['pair_gap_mm']}
    samples=defaultdict(list)
    for a in measured:
        k=a['candidate'],a['density_factor']
        n=samples[k]
        assert int(a['ordinal'])==len(n)+1
        n.append((*distance(a),float(a['t_s']),a['phase']))
    assert samples.keys()==known.keys()
    series=[];result=[]
    for k,values in sorted(samples.items()):
        ref=known[k]
        assert len(values)==int(ref['parallel_samples'])
        if k[1]=='1':
            for r,z,t,ph in sorted(values,key=lambda q:q[2]):
                if signed(r,z)<12:series.append((k[0],r,z,t,signed(r,z)))
        for delta in [0,.05,.10,.15,.20,.25]:
            gap,time,phase=min((signed(r,z-delta),t,ph) for r,z,t,ph in values)
            if not delta:
                assert abs(gap-float(ref['pair_gap_mm']))<1e-8
                assert abs(time-float(ref['pair_min_time_s']))<1e-8
                assert phase==ref['phase']
            result.append(dict(candidate=k[0],density_factor=k[1],half_length_sum_increment_mm=delta,
                               minimum_signed_mm=gap,minimum_time_s=time,phase=phase,below_minus_0p1=int(gap<-.1)))
    for (idx,r,z,t,g),b in zip(series,load(12),strict=True):
        assert idx==b['candidate']
        for v,h in [(r,'lateral_mm'),(z,'axial_mm'),(t,'t_s'),(g,'gap_mm')]:assert abs(v-float(b[h]))<1e-8
    print(f'Checked {len(measured)} parallel samples, {len(series)} plot rows and {len(known)} reference minima.')
    return result
def main(write=False):
    rows=build()
    p=D/'S32_axial_sensitivity.csv'
    if write:
        with p.open('w',encoding='utf8',newline='') as f:
            w=csv.DictWriter(f,fieldnames=rows[0]);w.writeheader();w.writerows(rows)
    for a,b in zip(rows,load(32),strict=True):
        for k,v in a.items():
            if isinstance(v,float):assert abs(v-float(b[k]))<1e-8,(k,v,b[k])
            else:assert str(v)==b[k]
    for z in rows:
        if z['density_factor']=='1':print(z['candidate'],z['half_length_sum_increment_mm'],round(z['minimum_signed_mm'],5))
if __name__=='__main__':main('--write' in sys.argv)

