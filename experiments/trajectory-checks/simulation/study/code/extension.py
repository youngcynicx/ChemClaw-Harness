"""Post hoc E-only exhaustion check when the first 16 proposals all failed.
Use extension.py --partial before all five-rule cases finish. Default requires all E runs.
"""
import sys,itertools,gc,collections
from pathlib import Path
from anchors import read,save
from sparse_post import collect,D,S,O
sys.path.insert(0,str(D/'code'))
import sparse_roots as sol
from chemclaw_v032.planning import geometry_candidates,required_modules
T=D/'raw/extended'
T.mkdir(parents=True,exist_ok=True)
sol.T=T
def test(loc):
    nominal=D/'raw/roots'/f'slot-{loc}-B1-3-E.json'
    orig,c,g=collect(nominal)
    if orig['initial']!='passed' or orig['planned']:return None
    p,l,w=sol.compile_campaign(dict(strategy='B1',layout_id=loc))
    work=[r for r in p['steps'] if r['id'] in p['groups'][0]['step_ids']]
    req=required_modules(w,work)
    menu=list(geometry_candidates(l,w,req,p['devices']['planning']['max_relocations']))
    n=len(menu)
    assert n>=len(c) and n>0
    sol.note('E exhaustive, stopping at first plan',loc,n)
    sol.case(loc,3,'E',G=n*67,C=n,tag='extended')
    path=T/f'extended-{loc}-B1-3-E.json'
    out,c2,g2=collect(path)
    for k in ('initial','overlay_sha256','program_sha256','scene_sha256','layout_sha256'):
        assert orig[k]==out[k],k
    for old,new in ((c,c2),(g,g2)):
        assert len(old)<=len(new)
        for a,b in zip(old,new):
            for k in a:
                if k not in ('key','cache_hit','hits'):assert a[k]==b[k],(loc,k,a,b)
    if not out['planned']:assert out['C']==n and out['reason']=='no_complete_skill_chain_within_candidate_model'
    # Keep actual first failed-pair evidence with each candidate, including its ordinal.
    raw=read(path)['groups'][0]
    for a in c2:
        a.update(first_pair='',first_gap_mm='')
        if a['outcome']=='audit':
            z=raw['audits'][a['A']-1];assert not z['ok']
            if z['bad']:
                a.update(first_pair='/'.join(z['bad'][0]['pair']),first_gap_mm=z['bad'][0]['gap_mm'])
    first=[q for q in g2 if q['position']==1]
    print('Direct extension',loc,out['planned'],out['G'],out['C'],len({q['preflight_sha256'] for q in first if q['preflight_sha256']}),
          'first successful generations',collections.Counter(q['first_pair'] for q in c2),flush=True)
    return out,c2,g2
def main(partial):
    out=[];cs=[];ms=[]
    for loc in sorted(read(D/'tests.json')):
        if partial and not (D/'raw/roots'/f'slot-{loc}-B1-3-E.json').exists():continue
        result=test(loc)
        if result:
            x,c,g=result;out.append(x);cs+=c;ms+=g
            gc.collect()
    dest=D/'probes' if partial else O
    for k,rows in [('S66_extensions',out),('S67_extension_items',cs),('S68_extension_calls',ms)]:
        if rows:save(dest/(k+'.csv'),rows)
if __name__=='__main__':main('--partial' in sys.argv)

