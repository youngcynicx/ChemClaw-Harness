"""Independent entrance layouts plus direct F4 and Q4 controls inside an isolated process."""
from pathlib import Path
import collections, json, gc, sys, inspect, difflib
import roots
from roots import S, compile_campaign, case, LAYOUTS
from anchors import save, read
from chemclaw_v032 import planning
out=S.parent/'paper/supplement'
def designs():
    rows=[]
    for loc in LAYOUTS:
        p,l,w=compile_campaign(dict(layout_id=loc,strategy='B1'))
        g=p['groups'][0]
        work=[r for r in p['steps'] if r['id'] in g['step_ids']]
        assert len(work)==63 and not any(t['kind']=='archive' for t in work)
        required=planning.required_modules(w,work)
        labels={dock:mod for mod,dock in l['placements'].items()}
        for key,dock in sorted(l['docks'].items()):
            x,y=dock['xy_mm'];mod=labels.get(key,'')
            rows.append(dict(layout=loc,dock=key,x_mm=x,y_mm=y,role=dock['role'],
                   unavailable=int(key in l.get('unavailable_docks',[])),module=mod,required=int(mod in required),
                   operations=len(work),move_cap=p['devices']['planning']['max_relocations'],
                   layout_sha256=roots.digest(l)))
    save(out/'S44_docks.csv',rows)
    print('Docks and initial module assignments',len(rows),flush=True)
def experiment():
    roots.T=S/'raw/cadence';roots.T.mkdir(exist_ok=True)
    orig=inspect.getsource(planning.plan_group)
    new=orig.replace('gate in ("P", "R", "E")','gate in ("F4", "Q4")').replace(
        'gate == "E" or len(prepared) == len(moves) + (gate == "P")',
        'len(prepared) == 4 or gate == "Q4" and len(prepared) % 4 == 0')
    assert new.count('Q4')==2 and new.count('F4')==1
    (S/'code/cadence.diff').write_text(''.join(difflib.unified_diff(orig.splitlines(True),new.splitlines(True),
                          'original plan_group','F4 and Q4 control')),encoding='utf8')
    temp={}
    exec(compile(new,'<cadence control>','exec'),planning.__dict__,temp)
    roots.plan_group=temp['plan_group']
    observed=[];orig_inspect=roots.AuditSequence.inspect
    def counted(self,items,*ar,**kw):
        if items:observed.append(len(items))
        yield from orig_inspect(self,items,*ar,**kw)
    roots.AuditSequence.inspect=counted
    rows=[]
    for idx,l in enumerate(('grid','split','shift_xp5')):
        for mode in (('F4','Q4') if idx!=1 else ('Q4','F4')):
            key='cadence-'+l+'-B1-3-'+mode
            observed.clear()
            case(l,3,mode,tag='cadence')
            value=read(roots.T/(key+'.json'));blocks=roots.T/(key+'.blocks')
            if observed:blocks.write_text(json.dumps(observed),encoding='utf8')
            audits=value['groups'][0]['audits']
            rows.append(dict(layout=l,rule=mode,G=value['G'],C=value['C'],A=len(audits),
                             poses=sum(x['n']+x['extra'] for x in audits),blocks=len(read(blocks)),
                             offered=sum(read(blocks)),planned=int(value['success']),
                             prefix_sha256=value.get('prefix_hash',''),layout_sha256=value['layout_hash']))
            gc.collect()
    save(out/'S46_cadence_controls.csv',rows)
if __name__=='__main__':
    designs()
    if '--controls' in sys.argv:experiment()

