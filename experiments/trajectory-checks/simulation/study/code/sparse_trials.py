"""Prospective model changes, one frozen rule, five direct schedules. No hardware execution.
Run sparse_trials.py prepare once and sparse_trials.py run 2 afterwards.
"""
from pathlib import Path
import hashlib,json,shutil,itertools,sys,copy,os,difflib,gc,time
from concurrent.futures import ProcessPoolExecutor,as_completed
from anchors import read,save,sha
S=Path(__file__).resolve().parents[1]
D=S/'sparse'
M=D/'model'
O=S.parent/'paper/supplement'
train=S/'raw/roots/alt-split-B1-3-E.json'
def put(path,obj):
    buf=(json.dumps(obj,sort_keys=True,indent=2,allow_nan=False)+'\n').encode()
    if path.exists():assert path.read_bytes()==buf,path
    else:path.write_bytes(buf)
def check_positions():
    original=read(train)
    assert original['success'] and original['gate']=='E' and original['loc']=='split' and original['width']==3
    data=original['groups'][0]
    last=0;indices=set()
    for q in data['candidates']:
        stop=q['audit_at'];c=data['audits'][last:stop];last=stop
        if c and not c[-1]['ok'] and len(c)<63+len(q['relocations']):
            indices.add(len(c))
    return sorted(indices)
def prep():
    positions=check_positions()
    assert positions==[1,2,3]
    for d in ('code','raw','probes'): (D/d).mkdir(parents=True,exist_ok=True)
    put(D/'frozen.json',dict(indices=positions,input=train.name,sha256=sha(train.read_bytes())))
    print('Frozen checkpoint positions',read(D/'frozen.json'),flush=True)
    if not M.exists():shutil.copytree(S/'model',M)
    grid=read(M/'configs/layouts/grid.json')
    base=read(M/'configs/layouts/split.json')
    dist=grid['table']['slot_spacing_mm']
    assert base['placements']['M04']=='D2' and 'stations' not in base and dist==30
    locs={}
    for axis,sign,item in itertools.product([0,1],[-1,1],['clamp','D2']):
        name=item.lower()+'_'+'xy'[axis]+('p' if sign>0 else 'm')+str(dist)
        v=copy.deepcopy(base)
        if item=='clamp':
            v['stations']={'clamp':copy.deepcopy(grid['stations']['clamp'])}
            v['stations']['clamp']['xyz_mm'][axis]+=sign*dist
        else:v['docks']['D2']['xy_mm'][axis]+=sign*dist
        v.update(layout_id=name,label=name)
        put(M/f'configs/layouts/{name}.json',v)
        locs[name]=dict(item=item,axis='xy'[axis],signed_mm=sign*dist)
    put(D/'tests.json',locs)
    difference=[]
    def overlay(src,dst,edits):
        orig=src.read_text(encoding='utf8')
        mod=orig
        for x,y in edits:
            assert mod.count(x)==1,(src,x)
            mod=mod.replace(x,y)
        dst.write_text(mod,encoding='utf8')
        difference.extend(difflib.unified_diff(orig.splitlines(True),mod.splitlines(True),src.relative_to(S).as_posix(),dst.relative_to(S).as_posix()))
    rel=Path('source/chemclaw_v032')
    overlay(S/'model'/rel/'configs.py',M/rel/'configs.py',[
        ('\n\ndef read_config', '\nLAYOUTS += '+repr(tuple(sorted(locs)))+'\n\ndef read_config')])
    overlay(S/'model'/rel/'planning.py',M/rel/'planning.py',[
        ('gate in ("P", "R", "E")','gate in ("P", "R", "E", "S", "F3")'),
        ('gate == "E" or len(prepared) == len(moves) + (gate == "P")',
         'gate == "E" or (gate == "S" and len(prepared) in '+repr(tuple(positions))+') or (gate == "F3" and len(prepared) == 3) or (gate in ("P", "R") and len(prepared) == len(moves) + (gate == "P"))')])
    overlay(S/'code/roots.py',D/'code/sparse_roots.py',[
        ('from chemclaw_v032.motion import MotionBackend,MotionRejected,pump_offset,SkillBuilder',
         'from chemclaw_v032.motion import MotionBackend,MotionRejected,pump_offset,SkillBuilder,trace_fingerprint'),
        ("rec['frames']=len(motion.frames)","rec['frames']=len(motion.frames)\n            rec['trace']=trace_fingerprint(motion.frames)"),
        ('        for index,item in enumerate(items):', '''        if items:self.blocks.append(dict(count=len(items),before=len(self.records)))
        for index,item in enumerate(items):'''),
        ("audits.records=trace['audits'];generated=trace['generation']","audits.records=trace['audits'];generated=trace['generation'];audits.blocks=trace['blocks']=[]")])
    (D/'code/overlay.diff').write_text(''.join(difference),encoding='utf8')
    print('New layout definitions',sorted(locs),'model overlay',sha((D/'code/overlay.diff').read_bytes()),flush=True)
def probe():
    sys.path.insert(0,str(D/'code'))
    import sparse_roots as impl
    from chemclaw_v032.motion import MotionBackend,SkillBuilder
    import mujoco,numpy as np
    tests=read(D/'tests.json')
    baseline=read(train)
    records=[]
    for loc in ['split']+sorted(tests):
        p,l,w=impl.compile_campaign(dict(layout_id=loc,strategy='B1'))
        backend=MotionBackend(loc)
        scene=backend.scene
        assert l==scene.layout and scene.layout_id==loc
        assert len(p['groups'][0]['step_ids'])==63
        data=mujoco.MjData(scene.model)
        raw=SkillBuilder(backend,w,w).frames[0]
        data.mocap_pos[:]=raw['mocap_pos'];data.mocap_quat[:]=raw['mocap_quat'];data.qpos[:]=raw['qpos']
        mujoco.mj_forward(scene.model,data)
        row=dict(layout=loc,**tests.get(loc,dict(item='reference',axis='',signed_mm=0)),
                 scene_sha256=backend.scene_sha256,layout_sha256=impl.digest(l),program_sha256=impl.digest(p))
        def xy(z):return scene.to_table(z)[:2]*1000.
        def put_xy(tag,pos):
            for a,v in zip('xy',pos):row[tag+'_'+a+'_mm']=round(v,9)
        for k,target in [('clamp',scene.station_pose('clamp','1')[0]),('D2',scene.dock_pose('D2')[0]),
                         ('M04',scene.position(w,'M04'))]:
            model=xy(data.body(k).xpos)
            q=xy(target)
            assert np.allclose(model,q,rtol=0,atol=1e-7),(k,q,model)
            if k=='M04':assert np.allclose(q,xy(scene.dock_pose('D2')[0]),rtol=0,atol=1e-7)
            put_xy(k+'_body',model);put_xy(k+'_target',q)
        print('Probed',loc,'clamp and rack',row['clamp_body_x_mm'],row['clamp_body_y_mm'],row['D2_body_x_mm'],row['D2_body_y_mm'],flush=True)
        if loc=='split':
            for k in ('scene','layout_hash','plan_hash'):assert baseline[k]==dict(scene=row['scene_sha256'],layout_hash=row['layout_sha256'],plan_hash=row['program_sha256'])[k]
        else:
            for k in ('clamp','D2','M04'):
                for a in 'xy':
                    f=k+'_body_'+a+'_mm'
                    delta=row['signed_mm'] if row['axis']==a and row['item']==('D2' if k=='M04' else k) else 0
                    assert abs(row[f]-records[0][f]-delta)<1e-6
        records.append(row)
        del backend,scene,data,raw
        gc.collect()
    assert len({r['scene_sha256'] for r in records})==9
    put(D/'probes/all.json',records)
    save(O/'S60_perturbations.csv',records)
def trial(pair):
    i,loc=pair
    sys.path.insert(0,str(D/'code'))
    import sparse_roots as impl
    assert impl.S==D
    assert read(D/'frozen.json')['sha256']==sha(train.read_bytes()) and check_positions()==[1,2,3]
    probe=next(v for v in read(D/'probes/all.json') if v['layout']==loc)
    order=['L','P','E','S','F3']
    order=order[i%5:]+order[:i%5]
    for gate in order:
        impl.note('One-slot change',loc,gate)
        impl.case(loc,3,gate,tag='slot')
        a=read(impl.T/f'slot-{loc}-B1-3-{gate}.json')
        assert all(probe[x]==a[y] for x,y in [('layout_sha256','layout_hash'),('program_sha256','plan_hash'),('scene_sha256','scene')])
        assert a['overlay']==sha((D/'code/overlay.diff').read_bytes())
        gc.collect()
    return loc
if __name__=='__main__':
    if 'prepare' in sys.argv:prep()
    if 'probe' in sys.argv:probe()
    if 'run' in sys.argv:
        assert (D/'probes/all.json').is_file()
        tests=sorted(read(D/'tests.json'),key=lambda x:(x.split('_')[1],x.split('_')[0]))
        with ProcessPoolExecutor(max_workers=int(sys.argv[-1])) as pool:
            fs=[pool.submit(trial,k) for k in enumerate(tests)]
            for f in as_completed(fs):print('Five rules checked',f.result(),flush=True)

