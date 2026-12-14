"""Rebuild the isolated experimental overlay from the unmodified local v0.3.2 release."""
from pathlib import Path
import hashlib, difflib, itertools, json, shutil, copy
S=Path(__file__).resolve().parents[1]
V=S.parents[1]/'ChemClaw_Harness_v0.3.2'
M=S/'model'
assert V.is_dir() and M.resolve()!=V.resolve()
for n in ('source','configs','baseline','cad','tests'):
    if not (M/n).exists(): shutil.copytree(V/n,M/n)
(M/'tools').mkdir(exist_ok=True)
for n in ('tools/run_validation.py','requirements.txt'): shutil.copy2(V/n,M/n)
diff=[]
def edit(name,edits):
    p=Path('source/chemclaw_v032')/name
    old=(V/p).read_text(encoding='utf8')
    new=old
    for a,b in edits:
        assert new.count(a)==1,(name,a)
        new=new.replace(a,b)
    (M/p).write_text(new,encoding='utf8')
    diff.extend(difflib.unified_diff(old.splitlines(True),new.splitlines(True),'a/'+p.as_posix(),'b/'+p.as_posix()))
base=json.loads((V/'configs/layouts/split.json').read_text(encoding='utf8'))
defs={k:json.loads((V/f'configs/layouts/{k}.json').read_text(encoding='utf8')) for k in ('grid','services','split')}
for ax,d in itertools.product((0,1),(-10,-5,5,10)):
    lab='shift_'+('xy'[ax])+('p' if d>0 else 'm')+str(abs(d))
    row=copy.deepcopy(base)
    row['docks']['D1']['xy_mm'][ax]+=d
    defs[lab]=dict(row,layout_id=lab,label=lab)
for perm in itertools.permutations(range(4)):
    if perm==(0,3,2,1): continue
    lab='perm_'+''.join(map(str,perm))
    row=copy.deepcopy(base)
    for mod,d in zip(('M01','M02','M04'),perm):
        row['placements'][mod]='D'+str(d)
    defs[lab]=dict(row,layout_id=lab,label=lab)
assert len(defs)==34
for k,v in defs.items():
    if k not in ['grid','services','split']:
        (M/f'configs/layouts/{k}.json').write_text(json.dumps(v,indent=2)+'\n',encoding='utf8')
(S/'derived/layouts.json').write_text(json.dumps(defs,indent=2)+'\n',encoding='utf8')
edit('configs.py',[("LAYOUTS = ('grid', 'services', 'split')","LAYOUTS = "+repr(tuple(defs)))])
edit('planning.py',[
    ('from collections import deque','from collections import deque\nimport os'),
    ('        prepared, preview = [], before','''        prepared, preview = [], before
        # P checks the exact relocation + first operation prefix. No execution occurs here.
        gate = os.environ.get("CHEM_PREFIX", "L")
        use_gate = group.get("batch_root") == "WORK-01" and gate in ("P", "R", "E")
        audited = 0'''),
    ('                preview = after\n            checked =', '''                preview = after
                if use_gate and (gate == "E" or len(prepared) == len(moves) + (gate == "P")):
                    segment = prepared[audited:]
                    dense_checks += sum(t.motion is not None for t in segment)
                    for j, validated in audits.inspect(segment, motion_rejected, check_control=check_control):
                        idx = audited + j
                        prepared[idx] = replace(prepared[idx], motion=validated)
                        if progress:
                            progress("skill_validated", {"candidate": attempted, "step_id": prepared[idx].step["id"],
                                      "group_id": group["id"], "completed_index": idx + 1, "total_steps": len(moves)+len(steps)})
                    audited = len(prepared)
            checked ='''),
    ('            dense_checks += checked','            dense_checks += checked - sum(item.motion is not None for item in prepared[:audited])'),
    ('            for index, validated in audits.inspect(prepared, motion_rejected, check_control=check_control):',
     '            for j, validated in audits.inspect(prepared[audited:], motion_rejected, check_control=check_control):\n                index = audited + j')
])
(S/'code/overlay.diff').write_text(''.join(diff),encoding='utf8')
for p in (V/'source').rglob('*.py'):
    if p.name not in {'configs.py','planning.py'}: assert p.read_bytes()==(M/p.relative_to(V)).read_bytes()
for p in (V/'configs').rglob('*.json'): assert p.read_bytes()==(M/p.relative_to(V)).read_bytes()
print('34 definitions, release + isolated overlay',hashlib.sha256((S/'code/overlay.diff').read_bytes()).hexdigest())
