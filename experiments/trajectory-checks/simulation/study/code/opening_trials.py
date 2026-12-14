"""On fresh D0 and D4 shifts, compare checks indexed by motion or by the first operation.
Requires the model and the instrumented search driver created in the slots stage.
"""
from pathlib import Path
import sys,shutil,copy,itertools,gc,difflib,os
from concurrent.futures import ProcessPoolExecutor,as_completed
from anchors import read,save,sha
from sparse_trials import put
S=Path(__file__).resolve().parents[1]
D=S/'opening';M=D/'model';O=S.parent/'paper/supplement'
rules=('E','P','H','S','S4')
docks={'D0':'M01','D4':'M03'}
def prepare():
    for d in ('code','raw','probes'): (D/d).mkdir(parents=True,exist_ok=True)
    if not M.exists():shutil.copytree(S/'model',M)
    base=read(M/'configs/layouts/split.json')
    grid=read(M/'configs/layouts/grid.json')
    dist=grid['table']['slot_spacing_mm']
    assert dist==30 and all(base['placements'][v]==k for k,v in docks.items())
    tests={}
    for axis,sign,item in itertools.product([0,1],[-1,1],docks):
        loc=item.lower()+'_'+'xy'[axis]+('p' if sign>0 else 'm')+str(dist)
        v=copy.deepcopy(base);v.update(layout_id=loc,label=loc)
        v['docks'][item]['xy_mm'][axis]+=sign*dist
        put(M/f'configs/layouts/{loc}.json',v)
        tests[loc]=dict(item=item,axis='xy'[axis],signed_mm=sign*dist)
    put(D/'tests.json',tests)
    rel=Path('source/chemclaw_v032')
    changes=[]
    def edit(src,dst,edits):
        orig=src.read_text(encoding='utf8');mod=orig
        for a,b in edits:
            assert mod.count(a)==1,a
            mod=mod.replace(a,b)
        dst.write_text(mod,encoding='utf8')
        changes.extend(difflib.unified_diff(orig.splitlines(True),mod.splitlines(True),src.relative_to(S).as_posix(),dst.relative_to(S).as_posix()))
    edit(S/'model'/rel/'configs.py',M/rel/'configs.py',[
        ('\n\ndef read_config', '\nLAYOUTS += '+repr(tuple(sorted(tests)))+'\n\ndef read_config')])
    edit(S/'model'/rel/'planning.py',M/rel/'planning.py',[
        ('gate in ("P", "R", "E")','gate in ("P", "R", "E", "S", "H", "S4")'),
        ('gate == "E" or len(prepared) == len(moves) + (gate == "P")',
         '''gate == "E" or
                        (gate == "S" and len(prepared) <= 3) or
                        (gate == "S4" and len(prepared) <= 4) or
                        (gate == "H" and len(prepared) <= len(moves)+1) or
                        (gate in ("P", "R") and len(prepared) == len(moves) + (gate == "P"))''')])
    driver=S/'sparse/code/sparse_roots.py'
    edit(driver,D/'code/opening_roots.py',[])
    changes.append('# Starting from instrumented driver sparse/code/sparse_roots.py, sha256 '+sha(driver.read_bytes())+'\n')
    (D/'code/overlay.diff').write_text(''.join(changes),encoding='utf8')
    print('Layout definitions',sorted(tests),'overlay',sha((D/'code/overlay.diff').read_bytes()),flush=True)
def probe():
    sys.path.insert(0,str(D/'code'))
    import opening_roots as impl
    from chemclaw_v032.motion import MotionBackend,SkillBuilder
    import mujoco,numpy as np
    tests=read(D/'tests.json')
    base=read(S/'raw/roots/alt-split-B1-3-E.json')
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
        for dock,rack in docks.items():
            for k,target in [(dock,scene.dock_pose(dock)[0]),(rack,scene.position(w,rack))]:
                model=xy(data.body(k).xpos);q=xy(target)
                assert np.allclose(model,q,rtol=0,atol=1e-7),(k,q,model)
                assert np.allclose(q,xy(scene.dock_pose(dock)[0]),rtol=0,atol=1e-7)
                for tag,pair in [('body',model),('target',q)]:
                    for a,v in zip('xy',pair):
                        f=k+'_'+tag+'_'+a+'_mm'
                        row[f]=round(v,9)
                        if loc!='split':
                            delta=row['signed_mm'] if row['axis']==a and row['item']==dock else 0
                            assert abs(row[f]-records[0][f]-delta)<1e-6
        if loc=='split':
            for k in ('scene','layout_hash','plan_hash'):assert base[k]==dict(scene=row['scene_sha256'],layout_hash=row['layout_sha256'],plan_hash=row['program_sha256'])[k]
        print('Verified',loc,[(row[k+'_body_x_mm'],row[k+'_body_y_mm']) for k in docks.values()],flush=True)
        records.append(row)
        del backend,scene,data,raw
        gc.collect()
    assert len({r['scene_sha256'] for r in records})==9
    put(D/'probes/all.json',records)
    save(O/'S78_required_racks.csv',records)
def trial(pair):
    i,loc=pair
    sys.path.insert(0,str(D/'code'))
    import opening_roots as impl
    assert impl.S==D
    probe=next(v for v in read(D/'probes/all.json') if v['layout']==loc)
    order=rules[i%5:]+rules[:i%5]
    for gate in order:
        impl.note('Required-rack start',loc,gate)
        impl.case(loc,3,gate,tag='opening')
        a=read(D/'raw/roots'/f'opening-{loc}-B1-3-{gate}.json')
        assert all(probe[x]==a[y] for x,y in [('layout_sha256','layout_hash'),('program_sha256','plan_hash'),('scene_sha256','scene')])
        assert a['overlay']==sha((D/'code/overlay.diff').read_bytes())
        gc.collect()
    return loc
if __name__=='__main__':
    if 'prepare' in sys.argv:prepare()
    if 'probe' in sys.argv:probe()
    if 'run' in sys.argv:
        assert (D/'probes/all.json').is_file()
        tests=sorted(read(D/'tests.json'),key=lambda x:(x.split('_')[1],x.split('_')[0]))
        with ProcessPoolExecutor(max_workers=int(sys.argv[-1])) as pool:
            fs=[pool.submit(trial,k) for k in enumerate(tests)]
            for f in as_completed(fs):print('Five rules checked',f.result(),flush=True)
