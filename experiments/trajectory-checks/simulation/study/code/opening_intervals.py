"""Geometry and joint increments for the interval check of two *applied* openings.

Read recorded motions. No model pose is sent to a device. Reconstruct the
two cylinders from the static mocaps or from the moving spindle, independently
of the evaluator's attachment propagation. Check every endpoint in S53.
"""
from pathlib import Path
import math,sys,json,gzip
from collections import defaultdict,Counter
from anchors import table,save,sha
S=Path(__file__).resolve().parents[1];O=S.parent/'paper/supplement'
sys.path[:0]=[str(S/'model/source'),str(O)]
from chemclaw_v032.motion import MotionBackend,trace_fingerprint
from budget import read
import numpy as np
import mujoco as mj

def at(m,f,i):
    return np.array(f['mocap_pos'][i]),np.array(f['mocap_quat'][i])
def rotate(q):
    a=np.zeros(9)
    q=np.asarray(q,dtype=np.float64)
    assert abs(np.linalg.norm(q)-1)<1.e-10
    mj.mju_quat2Mat(a,q/np.linalg.norm(q))
    return a.reshape(3,3)
def local(m,g,p,r):
    return 1000*(p+r@m.geom_pos[g]),r@rotate(m.geom_quat[g])[:,2]
def path(c):
    parent=S if c==13 else S/'positive_checked'
    r=parent/'raw/full/split-B1-P-3-360-16'
    p,=(r/'runs').iterdir()
    ev=[json.loads(s) for s in (p/'events.jsonl').open(encoding='utf8') if 'WORK-01-01-open_vial' in s]
    e,=[t for t in ev if t.get('trajectory') and t['step_id']=='WORK-01-01-open_vial']
    a,=[q for q in read(14 if c==13 else 55) if q['run_id']==e['run_id'] and q['seq']==str(e['seq'])]
    raw=(p/e['trajectory']).read_bytes()
    assert sha(raw)==e['trajectory_sha256']==a['compressed_sha256']
    z=json.loads(gzip.decompress(raw));f=z['frames']
    h=trace_fingerprint([{k:v for k,v in y.items() if k!='tcp_readback'} for y in f])
    assert h==a['preflight_sha256']
    return f,h,z['scene_sha256']
def chain(m,spindle):
    j=[];ids=[];links=[];u=spindle
    while u:
        links.append(1000*float(np.linalg.norm(m.body_pos[u])))
        if m.body_jntnum[u]:
            assert m.body_jntnum[u]==1
            z=m.body_jntadr[u]
            assert m.jnt_type[z]==mj.mjtJoint.mjJNT_HINGE and np.linalg.norm(m.jnt_pos[z])==0
            assert abs(np.linalg.norm(m.jnt_axis[z])-1)<1.e-12
            j.append(int(m.jnt_qposadr[z]));ids.append(int(z))
        u=m.body_parentid[u]
    assert j==list(range(6,-1,-1))
    return list(reversed(links)),list(reversed(ids))
def extract():
    b=MotionBackend('split')
    m=b.auditor.model
    data=mj.MjData(m)
    cyl,cap=[m.geom(k).id for k in ['V-W32__body','CAP-W64__shell']]
    assert all(m.geom_type[u]==mj.mjtGeom.mjGEOM_CYLINDER for u in (cyl,cap))
    vial,top,other,mod=[m.body_mocapid[m.body(k).id] for k in ['V-W32','CAP-W64','V-W64','M03']]
    assert min(vial,top,other,mod)>=0
    assert vial==m.body_mocapid[m.geom_bodyid[cyl]] and top==m.body_mocapid[m.geom_bodyid[cap]]
    spindle=m.body('right_rotary_spindle').id
    links,joints=chain(m,spindle)
    dims=np.concatenate([m.geom_size[u,:2] for u in (cyl,cap)])*1000
    offset=float(np.linalg.norm(m.geom_pos[cyl]))*1000
    plans={t['test']:t for t in read(52) if t['density_factor']=='2'}
    observations=defaultdict(list)
    for p in read(53):
        if p['density_factor']=='2':observations[int(plans[p['test']]['candidate']),int(p['frame'])].append(p)
    result=[]
    for candidate in [13,15]:
        f,h,scene=path(candidate)
        a,=[t for t in plans.values() if int(t['candidate'])==candidate]
        assert h==a['trace'] and scene==b.scene_sha256 and len(f)==int(a['base'])
        for i,k in enumerate(['radius_A_mm','half_A_mm','radius_B_mm','half_B_mm']):
            assert abs(float(a[k])-dims[i])<1.e-12
        # Verify fixed supports and both W64 transforms at all original frames.
        for u in (top,other,mod):
            assert all(all(s['mocap_'+k][u]==f[0]['mocap_'+k][u] for k in ('pos','quat')) for s in f)
        for k in ('CAP-W64','V-W64'):
            assert all(s['attachments'][k]==f[0]['attachments'][k] for s in f)
        assert f[0]['attachments']['CAP-W64']['anchor_body']=='V-W64'
        assert f[0]['attachments']['V-W64']['anchor_body']=='M03'
        assert all('M03' not in s['attachments'] for s in f)
        p0,q0=at(m,f[0],top);b0,baxis=local(m,cap,p0,rotate(q0))
        for i,(x,y) in enumerate(zip(f,f[1:])):
            q=np.array(x['qpos']);dq=np.array(y['qpos'])-q
            tx=x['attachments'].get('V-W32')
            ty=y['attachments'].get('V-W32')
            arm=bool(tx and tx==ty and tx['anchor_body']=='right_rotary_spindle')
            if arm:
                grav=np.asarray(tx['relative_pos']);orientation=rotate(tx['relative_quat'])
                length=1000*float(np.linalg.norm(grav))
            else:
                if tx and tx==ty:assert tx['anchor_body']=='M03'
                assert all(x['mocap_'+k][vial]==y['mocap_'+k][vial] for k in ('pos','quat'))
                p,qu=at(m,x,vial);acenter,axis=local(m,cyl,p,rotate(qu))
                length=0.
            err=0.
            rows=observations[candidate,i]
            assert rows[0]['fraction']=='0.0' and all(float(u['fraction'])==j/len(rows) for j,u in enumerate(rows))
            for u in rows+[observations[candidate,i+1][0]]:
                frac=1. if int(u['frame'])==i+1 else float(u['fraction'])
                assert abs(x['t_s']+frac*(y['t_s']-x['t_s'])-float(u['t_s']))<1e-10
                if arm:
                    data.qpos[:]=q+frac*dq
                    mj.mj_kinematics(m,data)
                    mat=data.xmat[spindle].reshape(3,3)
                    pos=data.xpos[spindle]+mat@grav
                    acenter,axis=local(m,cyl,pos,mat@orientation)
                disp,ax,bx=np.array([float(u[k]) for k in ('dx_mm','dy_mm','dz_mm','ax','ay','az','bx','by','bz')]).reshape(3,3)
                # Difference in projected cylinder support, uniformly in axis of projection.
                discrepancy=np.linalg.norm(acenter-b0-disp)+(dims[0]+dims[1])*np.linalg.norm(axis-ax)+(dims[2]+dims[3])*np.linalg.norm(baxis-bx)
                err=max(float(discrepancy),err)
            assert err<1e-6,(i,err)
            out=dict(candidate=candidate,frame=i,mode='spindle' if arm else 'fixed',start_s=x['t_s'],end_s=y['t_s'],
                     dense_parts=len(rows),link_lengths_mm=' '.join(map(str,links)),grip_mm=length,origin_mm=offset,
                     radial_extent_mm=math.hypot(*dims[:2]),max_support_error_mm=err,trace=h)
            for j in range(7):out['dq'+str(j+1)+'_rad']=float(dq[j])
            # Observed axis lines at the left endpoint, in the world basis and
            # relative to the stationary cap centre. No meshes or model files.
            if arm:
                data.qpos[:]=q
                mj.mj_kinematics(m,data)
            for j,g in enumerate(joints,1):
                out['axis'+str(j)]=' '.join(map(str,data.xaxis[g])) if arm else ''
                out['pivot'+str(j)+'_mm']=' '.join(map(str,1000*data.xanchor[g]-b0)) if arm else ''
            result.append(out)
    save(O/'S87_opening_intervals.csv',result)
    print('Rows',len(result),'modes',Counter(r['mode'] for r in result),'max discrepancy',max(r['max_support_error_mm'] for r in result))
    print('Link lengths mm',links)
if __name__=='__main__':extract()

