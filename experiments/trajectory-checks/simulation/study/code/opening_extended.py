"""Post hoc full-list comparison after the three D0 refusals of S79.
Use the identical planner and the same five rules. The application is never started.
"""
from pathlib import Path
import gc,itertools,sys,collections
from concurrent.futures import ProcessPoolExecutor,as_completed
from opening_trials import D,O,rules
from anchors import read,save
from sparse_post import collect
T=D/'raw/whole_menu'
def base(loc,g):
    return D/'raw/roots'/f'opening-{loc}-B1-3-{g}.json'
def paths():
    for loc in sorted(read(D/'tests.json')):
        a=[read(base(loc,g)) for g in rules]
        if all(t['initial']=='passed' and not t['success'] and t['C']==16 for t in a):
            yield loc
def run(loc):
    sys.path.insert(0,str(D/'code'))
    import opening_roots as sol
    from chemclaw_v032.planning import geometry_candidates,required_modules
    assert sol.S==D
    sol.T=T
    p,l,w=sol.compile_campaign(dict(strategy='B1',layout_id=loc))
    work=[r for r in p['steps'] if r['id'] in p['groups'][0]['step_ids']]
    assert len(work)==63 and p['devices']['planning']['max_relocations']==4
    req=required_modules(w,work)
    menu=list(geometry_candidates(l,w,req,4))
    n=len(menu)
    assert n>=16
    for gate in rules:
        sol.note('Extend past 16, stopping at first plan',loc,gate,n)
        sol.case(loc,3,gate,G=n*67,C=n,tag='whole')
        gc.collect()
    return loc
def produce(locations):
    runs=[];cs=[];gs=[]
    for loc in locations:
        for gate in rules:
            before,a,b=collect(base(loc,gate),D)
            after,x,y=collect(T/f'whole-{loc}-B1-3-{gate}.json',D)
            for k in ('initial','overlay_sha256','program_sha256','scene_sha256','layout_sha256','layout','gate'):
                assert before[k]==after[k]
            for old,new in ((a,x),(b,y)):
                assert len(old)<=len(new)
                for t,u in zip(old,new):
                    for k in t:
                        if k not in ('key','cache_hit','hits'):assert t[k]==u[k],(loc,k,t[k],u[k])
            if not after['planned']:
                assert after['C']==after['cap_C'] and after['reason']=='no_complete_skill_chain_within_candidate_model'
            assert after['cap_G']==67*after['cap_C']
            after['extra_positions']={'S':'1 2 3','S4':'1 2 3 4','P':'m+1','H':'1 to m+1','E':'each'}[gate]
            after['fits_360_full_list']=int(bool(after['planned']) and after['G']<=360)
            runs.append(after);cs+=x;gs+=y
            print(loc,gate,after['planned'],after['G'],after['C'],after['batches'],flush=True)
    assert len(runs)==15
    for name,v in [('S89_longer_searches',runs),('S90_longer_candidates',cs),('S91_longer_calls',gs)]:
        save(O/(name+'.csv'),v)
if __name__=='__main__':
    locations=list(paths())
    assert locations==['d0_xm30','d0_xp30','d0_ym30']
    if 'run' in sys.argv:
        T.mkdir(parents=True,exist_ok=True)
        with ProcessPoolExecutor(max_workers=int(sys.argv[-1])) as pool:
            results=[pool.submit(run,k) for k in locations]
            for z in as_completed(results):print('Extended all rules',z.result(),flush=True)
    if 'join' in sys.argv:produce(locations)

