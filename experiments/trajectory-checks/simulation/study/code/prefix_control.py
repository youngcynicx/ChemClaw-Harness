"""Single-search memory of failed relocation prefixes. New model, read-only upstream assets."""
from pathlib import Path
import csv,sys,json,subprocess,shutil,difflib,hashlib,os,collections,time
from summarize import root
from anchors import save,read,sha
S=Path(__file__).resolve().parents[1]
T=S/'prefix';D=S.parent/'paper/supplement'
mark='failed_relocation_prefix'
def setup():
    assert not (T/'model').exists(),'The experimental overlay already exists. Use run or post.'
    shutil.copytree(S/'model',T/'model')
    (T/'code').mkdir(exist_ok=True)
    p=T/'model/source/chemclaw_v032/planning.py'
    a=b=p.read_text(encoding='utf8')
    for x,y in [
        ('    for candidate in candidates:\n        if attempted','    blocked = {}\n    for candidate in candidates:\n        if attempted'),
        ('            for step in moves + steps:', '''            ordered = tuple(tuple(pair) for pair in candidate.relocations)
            for k in range(1, len(ordered) + 1):
                if ordered[:k] in blocked:
                    step = moves[k - 1]
                    raise Rejected("failed_relocation_prefix", step_id=step["id"],
                                   earlier=blocked[ordered[:k]], failed_position=k)
            for step in moves + steps:'''),
        ('            record = {"candidate": attempted, "step_id": step["id"], "kind": step["kind"],',
         '''            if error.details.get("kind") == "independent_audit" and step["kind"] == "relocate_module":
                k = next(i for i, m in enumerate(moves, 1) if m["id"] == step["id"])
                assert ordered[:k] not in blocked
                blocked[ordered[:k]] = attempted
            record = {"candidate": attempted, "step_id": step["id"], "kind": step["kind"],''')]:
        assert b.count(x)==1,(x,b.count(x))
        b=b.replace(x,y)
    p.write_text(b,encoding='utf8')
    change=''.join(difflib.unified_diff(a.splitlines(True),b.splitlines(True),'original/../planning.py','local/../planning.py'))
    (T/'code/overlay.diff').write_text((S/'code/overlay.diff').read_text(encoding='utf8')+change,encoding='utf8')
    (T/'code/prefix.diff').write_text(change,encoding='utf8')
    shutil.copyfile(S/'code/roots.py',T/'code/roots.py')
    print('Control variant for the Split working group only.',sha((T/'code/prefix.diff').read_bytes()))
def run():
    for g in 'LPRE':
        subprocess.run([sys.executable,'-B','-u',str(T/'code/roots.py'),'single','split','3',g,'B1','1080','16','prefix'],check=True)
def post():
    rows=[]
    for g in 'LRPE':
        x=read(T/'raw/roots'/f'prefix-split-B1-3-{g}.json')
        assert x['complete'] and x['success'] and x['limit']==[1080,16]
        assert x['overlay']==sha((T/'code/overlay.diff').read_bytes())
        cs=[];v=[];paths=[]
        r=root(x,cs,v,paths)
        details={int(c['candidate']):c.get('detail',{}) for c in x['groups'][0]['candidates']}
        for c in cs:
            rank=int(c['C']);d=details.get(rank,{})
            is_skip=c['reason']==mark
            assert is_skip==(c['G_inc']==0)
            if is_skip:assert d['earlier']<rank and d['failed_position']<=len(c['moves'].split())
            rows.append(dict(layout=x['loc'],gate=g,C=rank,moves=c['moves'],
                outcome='prefix' if is_skip else c['outcome'],from_C=d['earlier'] if is_skip else '',
                position=d['failed_position'] if is_skip else '',G_inc=c['G_inc'],A_inc=c['A_inc'],
                G=c['G'],A=c['A'],prefix_sha256=r['prefix_sha256'] if c['outcome']=='selected' else '',
                calls_sha256=c['calls_sha256'],audits_sha256=c['audits_sha256'],
                scene_sha256=r['scene_sha256'],program_sha256=r['program_sha256'],overlay_sha256=x['overlay']))
        print(g,r['G'],r['A'],r['C'],[t['C'] for t in rows if t['gate']==g and t['outcome']=='prefix'])
    save(D/'S72_direct_prefix.csv',rows)
if __name__=='__main__':
    for mode in sys.argv[1:]:
        {'setup':setup,'run':run,'post':post}[mode]()

