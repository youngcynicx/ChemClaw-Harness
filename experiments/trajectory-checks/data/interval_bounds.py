"""Interval bounds for one moving cylinder relative to one fixed cylinder.

The only supported motions are the W32 openings of proposals 13 and 15 in
the specified Split B1 searches. Read the derivation and scope in S10.4.
Run with Python 3.10+ and assertions enabled. No simulator packages.
"""
from collections import defaultdict
from pathlib import Path
import csv,sys,math
from budget import read
D=Path(__file__).resolve().parent
if not __debug__:raise RuntimeError('Use Python without -O.')
R=1500.0                         # mm, upper bound on the length sum, checked below
PAD=0.00001                      # mm, numerical allowance, not a physical tolerance
def dot(x,y):return x[0]*y[0]+x[1]*y[1]+x[2]*y[2]
def mul(x,s):return (x[0]*s,x[1]*s,x[2]*s)
def add(x,y):return (x[0]+y[0],x[1]+y[1],x[2]+y[2])
def neg(x):return (-x[0],-x[1],-x[2])
def norm(x):return math.sqrt(dot(x,x))
def unit(x):return mul(x,1/norm(x))
def outer(a,b):return a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]
def projection(d,a):return add(d,mul(a,-dot(d,a)))
def toward(d,a,r,h,rs,hs):
    """A feasible point relative to the cylinder centre in the direction d."""
    z=h*min(1.,max(-1.,dot(d,a)/hs))
    side=projection(d,a)
    q=add(mul(a,z),mul(side,r/max(rs,norm(side))))
    assert abs(dot(q,a))<=h+1.e-9 and norm(projection(q,a))<=r+1.e-9
    return q
def witness(d,a,b,dims):
    r,h,s,k=dims
    # d is centre A minus centre B. Construct two points in the cylinders.
    u=toward(neg(d),a,r,h,r+s,h+k)
    v=toward(d,b,s,k,r+s,h+k)
    return add(add(d,u),neg(v))
def pose(d,a,b,dims):
    a=unit(a);b=unit(b)
    w=witness(d,a,b,dims)
    directions=[]
    for v in (d,a,b,projection(d,a),projection(d,b),outer(a,b),w):
        if norm(v)>1.e-8:
            n=unit(v);directions.append(neg(n) if dot(n,d)<0 else n)
    return d,a,b,directions,norm(w)
def signed_gap(n,p,dims):
    d,a,b=p[:3]
    return dot(n,d)-dims[0]*norm(outer(n,a))-dims[1]*abs(dot(n,a))-dims[2]*norm(outer(n,b))-dims[3]*abs(dot(n,b))
def segment(l,r,dims,curvature):
    # One common *oriented* axis per trial. Taking absolute values separately
    # at the two ends could incorrectly accept a path through the obstacle.
    directions=l[3]+r[3]
    average=add(l[0],r[0])
    if norm(average)>1.e-8:directions.append(unit(average))
    best=max(min(signed_gap(n,l,dims),signed_gap(n,r,dims)) for n in directions)
    return best-curvature/8.-PAD
def tests():
    z=(0.,0.,1.);x=(1.,0.,0.)
    dims=(2.,10.,2.,10.)
    for d,expected in [((0,0,25),5),((6,0,0),2),((4,0,20),0),((7,0,24),5)]:
        a=pose(d,z,neg(z),dims)
        assert abs(a[-1]-expected)<1e-10
        assert abs(segment(a,a,dims,0)+PAD-expected)<1e-9
    a=pose((6,0,0),z,z,dims);b=pose((9,0,0),z,z,dims)
    assert abs(segment(a,b,dims,0)+PAD-2)<1e-9
    assert segment(a,pose((-6,0,0),z,z,dims),dims,0)<0
    # Two endpoints with positive space. The midpoint of a circular arc
    # intrudes into the other body. The curvature term must cover the sag.
    theta=.4;rad=80.;gap=1.
    ends=[(gap+4.,s*rad*math.sin(theta/2),0) for s in [-1,1]]
    p,q=[pose(d,z,z,dims) for d in ends]
    true_mid=gap-rad*(1-math.cos(theta/2))
    assert segment(p,q,dims,0)>0> true_mid>=segment(p,q,dims,rad*theta**2)
    assert abs(pose((20,0,0),z,x,(2.,10.,1.,3.))[-1]-15)<1e-8
def decode(r,dims):
    d,a,b=[tuple(float(r[k]) for k in cols) for cols in [('dx_mm','dy_mm','dz_mm'),('ax','ay','az'),('bx','by','bz')]]
    assert max(abs(norm(a)-1),abs(norm(b)-1))<1e-11
    return pose(d,a,b,dims)
def groups():
    setting={(int(r['candidate']),int(r['density_factor'])):r for r in read(52)}
    args={v['test']:k[0] for k,v in setting.items()};records=defaultdict(lambda:defaultdict(list))
    for r in read(53):
        key=(args[r['test']],int(r['density_factor']))
        records[key][int(r['frame'])].append(r)
    intervals=defaultdict(list)
    for t in read(87):intervals[int(t['candidate'])].append(t)
    assert set(intervals)=={13,15}
    assert len(setting)==len(records)==4
    for c in sorted(intervals):
        inp=intervals[c]
        fine=records[c,2]
        for density in [0,1,2]:
            base=setting[c,max(1,density)]
            dims=tuple(float(base[k]) for k in ['radius_A_mm','half_A_mm','radius_B_mm','half_B_mm'])
            z=records[c,max(1,density)]
            assert len(z)==int(base['base'])==len(inp)+1
            for i in range(len(z)):
                assert len(fine[i])%len(z[i])==0
                step=len(fine[i])//len(z[i])
                for a,b in zip(z[i],fine[i][::step],strict=True):
                    for col in ('fraction','t_s','dx_mm','dy_mm','dz_mm','ax','ay','az','bx','by','bz'):
                        assert abs(float(a[col])-float(b[col]))<1.e-10
            yield c,density,base,dims,inp,z
def rodrigues(a,x,theta):
    # Rotation of a free vector x about the unit vector a.
    co=math.cos(theta)
    return add(add(mul(x,co),mul(outer(a,x),math.sin(theta))),mul(a,(1-co)*dot(a,x)))
def replay(t,n,pts,dims):
    """Recover the relative cylinder pose by finite rotations about the
    observed joint lines at the start of this frame. Distal acts first.
    No meshes, external kinematics library or interpolated FK oracle.
    """
    data=[]
    for j in range(7,0,-1):
        axis=tuple(map(float,t['axis'+str(j)].split()))
        p=tuple(map(float,t['pivot'+str(j)+'_mm'].split()))
        assert len(axis)==len(p)==3 and abs(norm(axis)-1)<1.e-10
        data.append((unit(axis),p,float(t['dq'+str(j)+'_rad'])))
    err=0.
    for k,z in enumerate(pts[1:],1):
        d,a,b=pts[0][:3]
        for hinge,p,dq in data:
            theta=dq*k/n
            d=add(p,rodrigues(hinge,add(d,neg(p)),theta))
            a=rodrigues(hinge,a,theta)
        err=max(err,math.dist(d,z[0])+sum(dims[:2])*math.dist(a,z[1])+sum(dims[2:])*math.dist(b,z[2]))
    return err
def evaluate(c,density,base,dims,inp,z):
    lower=upper=math.inf
    moving=negatives=under=intervals=0
    errors=0.;replay_error=0.;max_turn=0.;max_curve=0.;chain=0.
    for j,t in enumerate(inp):
        assert int(t['frame'])==j and t['trace']==base['trace']
        assert abs(float(t['start_s'])-float(z[j][0]['t_s']))<1.e-8 and abs(float(t['end_s'])-float(z[j+1][0]['t_s']))<1.e-8
        assert t['mode'] in ('fixed','spindle')
        errors=max(errors,float(t['max_support_error_mm']))
        assert errors<PAD/10
        if density==2:assert int(t['dense_parts'])==len(z[j])
        q=z[j] if density else z[j][:1]
        n=len(q);intervals+=n
        assert all(abs(float(r['fraction'])-i/n)<1e-11 for i,r in enumerate(q))
        links=list(map(float,t['link_lengths_mm'].split()))
        assert len(links)==9 and min(links)>=0
        assert abs(float(t['radial_extent_mm'])-math.hypot(*dims[:2]))<1e-10
        assert float(t['origin_mm'])>=0 and float(t['grip_mm'])>=0
        span=sum(links)+sum(float(t[k]) for k in ('grip_mm','origin_mm','radial_extent_mm'))
        assert span<R
        pts=[decode(a,dims) for a in q+[z[j+1][0]]]
        if t['mode']=='spindle':
            replay_error=max(replay_error,replay(t,n,pts,dims))
            assert replay_error<PAD/10,(c,j,replay_error)
            moving+=n
            turn=sum(abs(float(t[f'dq{k}_rad'])) for k in range(1,8))/n
            chain=max(chain,span)
            max_turn=max(turn,max_turn)
        else:
            turn=0.
            assert all(math.dist(pts[0][0],a[0])<1e-8 and math.dist(pts[0][1],a[1])<1e-10 for a in pts)
        assert all(math.dist(pts[0][2],a[2])<1e-10 for a in pts)
        curv=R*turn*turn;max_curve=max(max_curve,curv/8)
        for i,a in enumerate(pts):
            value=a[-1]+PAD
            if value<upper:
                high=(j,i/n);upper=value
        for i,(l,r) in enumerate(zip(pts,pts[1:])):
            value=segment(l,r,dims,curv)
            negatives+=value<=0
            under+=value<.10
            if value<lower:
                low=(j,i/n,(i+1)/n,curv/8);lower=value
    assert lower<=upper and high and low
    return dict(candidate=c,density=density,original_intervals=len(inp),subintervals=intervals,moving_parts=moving,
                max_chain_mm=chain,max_support_error_mm=errors,max_replay_error_mm=replay_error,max_turn_rad=max_turn,max_bow_mm=max_curve,numerical_mm=PAD,
                lower_mm=lower,critical_frame=low[0],fraction0=low[1],fraction1=low[2],critical_bow_mm=low[3],
                upper_mm=upper,witness_frame=high[0],witness_fraction=high[1],not_positive=negatives,below_0p1=under)
def main(write=False):
    tests();rows=[]
    for args in groups():
        z=evaluate(*args);rows.append(z)
        print(z['candidate'],z['density'],z['subintervals'],'intervals, gap in mm',z['lower_mm'],z['upper_mm'],
              'unresolved for 0 / 0.10',z['not_positive'],z['below_0p1'],flush=True)
    assert len(rows)==6
    if write:
        with (D/'S88_interval_bounds.csv').open('w',encoding='utf8',newline='') as f:
            wr=csv.DictWriter(f,fieldnames=rows[0]);wr.writeheader();wr.writerows(rows)
    else:
        for z,t in zip(rows,read(88),strict=True):
            assert set(z)==set(t)
            for k in z:assert math.isclose(z[k],float(t[k]),rel_tol=1e-9,abs_tol=1.e-9),(k,z[k],t[k])
    return rows
if __name__=='__main__':main('--write' in sys.argv)

