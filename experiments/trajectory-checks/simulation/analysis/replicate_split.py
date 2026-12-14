"""Run four offline planning checks in two genuinely empty working directories.
Use the simulator interpreter and a trusted local ChemClaw Harness v0.3.2 release.
No archive of applied motions, active robot, server or network connection is used.
"""
from pathlib import Path
import argparse, csv, json, hashlib, os, shutil, subprocess, sys, datetime
D = Path(__file__).resolve().parents[1]
# In Git the full reference data are adjacent to simulation/. A staged copy
# has its own reference/ directory. Generated rows always stay in the new run.
REFERENCE = D/'reference' if (D/'reference'/'SHA256SUMS.txt').is_file() else D.parent/'data'
files = ('prepare.py','roots.py','summarize.py','anchors.py')
def now():
    return datetime.datetime.now().astimezone().isoformat(timespec='seconds')
def sha(p):
    h = hashlib.sha256()
    with p.open('rb') as f:
        for b in iter(lambda: f.read(2**20), b''):
            h.update(b)
    return h.hexdigest()
def dump(p,obj):
    p.write_text(json.dumps(obj,ensure_ascii=False,sort_keys=True,indent=2)+'\n',encoding='utf8')
def inventory(src):
    r = {}
    for root in ('source','configs','baseline','cad','tests'):
        for p in sorted((src/root).rglob('*')):
            if not p.is_file() or '__pycache__' in p.parts or p.suffix=='.pyc':continue
            r[p.relative_to(src).as_posix()] = sha(p)
    for name in ('tools/run_validation.py','requirements.txt'):
        r[name] = sha(src/name)
    assert 'source/chemclaw_v032/planning.py' in r
    return r
def table(out,n):
    folder = REFERENCE if out == D else out/'paper/supplement'
    f, = folder.glob(f'S{n:02d}_*.csv')
    with f.open(encoding='utf-8-sig',newline='') as stream:
        return list(csv.DictReader(stream))
def launch(work,task,*args):
    code=work/'study/code'
    params=[sys.executable,'-B','-u','-X','utf8',str(code/task),*map(str,args)]
    env=os.environ.copy()
    for key in ('PYTHONPATH','PYTHONHOME','CHEM_PREFIX','CHEM_DISTANCE'):env.pop(key,None)
    env.update(TEMP=str(work/'tmp'),TMP=str(work/'tmp'),PYTHONDONTWRITEBYTECODE='1',PYTHONUTF8='1',
               OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1',MKL_NUM_THREADS='1')
    print(now(),work.name,task,*args,flush=True)
    subprocess.run(params,cwd=work,env=env,check=True)
def new_copy(dest,source,inventory0,stock):
    for name in ('study/code','study/derived','paper/supplement','tmp'):
        (dest/name).mkdir(exist_ok=False,parents=True)
    code=dest/'study/code'
    for name in files:
        shutil.copyfile(D/'study/code'/name,code/name)
    model=dest/'study/model'
    if stock:
        for k in ('source','configs','baseline','cad','tests'):
            shutil.copytree(source/k,model/k)
        (model/'tools').mkdir(exist_ok=True)
        for k in ('tools/run_validation.py','requirements.txt'):
            shutil.copyfile(source/k,model/k)
        (code/'overlay.diff').write_bytes(b'')
        assert inventory(model)==inventory0
    else:
        p=code/'prepare.py'
        t=p.read_text(encoding='utf8')
        token="V=S.parents[1]/'ChemClaw_Harness_v0.3.2'"
        assert t.count(token)==1
        p.write_text(t.replace(token,'V=Path('+repr(str(source))+')'),encoding='utf8')
        launch(dest,'prepare.py')
        current=inventory(model)
        changes={k for k in inventory0 if current[k]!=inventory0[k]}
        assert changes=={'source/chemclaw_v032/configs.py','source/chemclaw_v032/planning.py'},changes
        additional=sorted(set(current)-set(inventory0))
        assert len(additional)==31 and all(k.startswith('configs/layouts/') for k in additional)
    assert not (dest/'study/raw').exists()
def subset(z,key):
    return [v for v in z if v['key']==key]
def compare(r,t,attrs,ref):
    assert len(r)==len(t)>0,(ref,len(r),len(t))
    total=0
    for i,(x,y) in enumerate(zip(r,t)):
        assert x.keys()==y.keys(),ref
        for k in sorted(x.keys()-attrs):
            assert x[k]==y[k],(ref,i,k,x[k],y[k])
            total+=1
    return dict(n=len(r),fields_checked=total)
def check(dest,stock):
    report={}
    skip={'elapsed_s','hits','cache_hit'}
    if stock:skip.add('overlay_sha256')
    for gate in ('L' if stock else 'PL'):
        key='main-split-B1-3-'+gate
        section={}
        for n in range(18,22):
            a=subset(table(dest,n),key)
            b=subset(table(D,n),key)
            section[f'S{n}']=compare(a,b,skip,key)
            if n==18:
                section['G_C_A']=[int(a[0][k]) for k in ('G','C','A')]
                section['selected_sha256']=a[0]['prefix_sha256']
        report[gate]=section
    if stock:
        key='nominal-split-B1-3-L'
        req,=subset(table(dest,18),key)
        full,=[z for z in table(D,13) if z['case']=='split-B1-L-3-360-16']
        assert req['reason']==full['reason']=='budget_exhausted'
        assert req['G']==full['work_G']=='360' and req['C']==full['work_C']=='7'
        assert req['vials']==req['prefix_steps']==full['paths']==full['work_vials']=='0'
        cs=subset(table(dest,19),key)
        assert cs[-1]['outcome']=='interrupted' and cs[-1]['G_inc']=='7'
        report['nominal']={'G_C_A':[int(req[k]) for k in ('G','C','A')],'reason':req['reason'],
            'first_six':compare(cs[:6],subset(table(D,19),'main-split-B1-3-L')[:6],skip|{'key'},key)}
    report['excluded_fields']=sorted(skip)
    return report
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--release',type=Path,required=True,help='Trusted v0.3.2 release directory')
    p.add_argument('--out',type=Path,required=True,help='New local directory, outside the release')
    opt=p.parse_args()
    source=opt.release.resolve(strict=True)
    dest=opt.out.resolve()
    if source in dest.parents or source==dest:p.error('Output must be outside the release.')
    if dest.exists():p.error('Choose an unused output directory.')
    if not (REFERENCE/'SHA256SUMS.txt').is_file():p.error('Cannot find the reference data.')
    if D in dest.parents or REFERENCE in dest.parents:p.error('Use a separate working directory for the output.')
    import mujoco,numpy
    started=now()
    hashes=inventory(source)
    dest.mkdir(parents=True)
    dump(dest/'input_sha256.json',hashes)
    details={'start':started,'python':sys.version,'numpy':numpy.__version__,'mujoco':mujoco.__version__,
             'simulator_files':len(hashes),'input_inventory_sha256':sha(dest/'input_sha256.json'),
             'scripts':{k:sha(D/'study/code'/k) for k in files}}
    dump(dest/'environment.json',details)
    for branch in ('release','overlay'):
        root=dest/branch
        stock=branch=='release'
        new_copy(root,source,hashes,stock)
        if stock:
            launch(root,'roots.py','single','split',3,'L','B1',360,16,'nominal')
        for gate in ('L' if stock else 'PL'):
            launch(root,'roots.py','single','split',3,gate,'B1',1080,16,'main')
        launch(root,'summarize.py','--partial')
        report=check(root,stock)
        if stock:assert inventory(root/'study/model')==hashes
        dump(root/'match.json',report)
        details[branch]=report
        print(now(),branch,'complete',report,flush=True)
    assert inventory(source)==hashes
    details['end']=now()
    details['release_unchanged']=True
    dump(dest/'report.json',details)
    print('Release and overlay checks passed.',flush=True)
if __name__=='__main__':
    if not __debug__:raise RuntimeError('Assertions required. Omit -O.')
    main()
