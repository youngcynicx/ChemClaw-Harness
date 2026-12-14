"""Local numerical cross-check. Reconstruct the recorded motion with the auditor's
attachment code. Alternate nearest-point projections on the two finite cylinders
around each limiting interval. This check only samples the indicated raw frames.
"""
import numpy as np, math, json
from opening_intervals import S,O,mj,MotionBackend,read,path
from chemclaw_v032.audit import State,normalized_linear_quat,interpolated_contacts

def project(p,c,a,r,h):
    d=p-c;l=a@d
    side=d-l*a
    return c+min(h,max(-h,l))*a+side*(r/max(r,np.linalg.norm(side)))
def check_point(va,vb):
    ca,ax,r,h=va
    cb,bx,r2,h2=vb
    x=project(cb,*va)
    for iteration in range(1,81):
        y=project(x,*vb)
        z=project(y,*va)
        if np.linalg.norm(z-x)<1.e-11:break
        x=z
    sep=z-y;upper=np.linalg.norm(sep)
    n=sep/upper
    lower=n@(ca-cb)-r*np.linalg.norm(np.cross(n,ax))-r2*np.linalg.norm(np.cross(n,bx))-h*abs(n@ax)-h2*abs(n@bx)
    assert lower<=upper+1.e-8
    return float(upper),float(lower),iteration
def inspect(a,c,z,h):
    i=int(z['critical_frame'])
    assert z['critical_frame']==z['witness_frame']
    f,trace,scene=path(c);m=a.model
    assert trace==h
    first,last=[State.read(m,u) for u in f[i:i+2]]
    common={k:v for k,v in first.attachments.items() if last.attachments.get(k)==v}
    attachments=a.moving_attachments(common,first,last)
    assert attachments
    steps=2048
    ids=[m.geom(k).id for k in ('V-W32__body','CAP-W64__shell')]
    def one(u):
        s=State(first.t+u*(last.t-first.t),first.qpos+u*(last.qpos-first.qpos),
              first.pos+u*(last.pos-first.pos),normalized_linear_quat(first.quat,last.quat,u),last.phase,
              interpolated_contacts(first,last,u),common,{},first.volumes,None,None)
        a.place(s,attachments,recompute=True)
        mj.mj_fwdPosition(m,a.data)
        val=[(a.data.geom_xpos[g].copy()*1000,a.data.geom_xmat[g].reshape(3,3)[:,2].copy(),*list(m.geom_size[g,:2]*1000)) for g in ids]
        return check_point(*val)
    r=[one(j/steps) for j in range(steps+1)]
    value,j=min((t[0],j) for j,t in enumerate(r))
    error=value-r[j][1]
    print(c,j,value,error,r[j][1],z['lower_mm'],z['upper_mm'],flush=True)
    # Primal and dual can exchange order at roundoff. Check each against the
    # padded interval, and require an absolute primal-dual residual under 1e-6 mm.
    assert -1.e-9<=error<1.e-6
    assert all(float(z['lower_mm'])<=x<=float(z['upper_mm']) for x in (value,r[j][1]))
    assert min(x[0] for x in r)>=float(z['lower_mm'])
    return dict(candidate=c,original_frame=i,points=steps+1,nearest_fraction=j/steps,primal_mm=value,
                dual_mm=r[j][1],max_iterations=max(x[2] for x in r),largest_interval_mm=max(x[0]-x[1] for x in r),
                trace=trace)
def main():
    a=MotionBackend('split').auditor
    result=[]
    for z in read(88):
        if z['density']!='2':continue
        c=int(z['candidate'])
        y,=[t for t in read(52) if t['candidate']==z['candidate'] and t['density_factor']=='2']
        r=inspect(a,c,z,y['trace'])
        print(r,flush=True);result.append(r)
    assert len(result)==2
    (S/'derived/interval_local.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf8')
if __name__=='__main__':main()
