"""Execute controlled full campaigns in the isolated simulator with a fresh cache per run."""
from pathlib import Path
import os,sys,json,hashlib,time
S=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(S/'model/source'),str(S/'model/tools')]
import chemclaw_v032.runtime as rt
from chemclaw_v032.scheduling import fallback_schedule
from chemclaw_v032.world import refresh_progress
from chemclaw_v032.protocol import Rejected
from run_validation import run_case
def run(key,workers):
    from chemclaw_v032 import planning
    # Features are bound only for this process. Do not write to historical campaign directories.
    import numpy,mujoco
    loc,st,gate,w,g,c=key.split('-')
    os.environ['CHEM_PREFIX']=gate
    spec=dict(layout=loc,strategy=st,gate=gate,work_width=int(w),work_G=int(g),work_C=int(c),
              workers=workers,cold_initial_cache=True,unmodified_downstream=True,python=sys.version,
              numpy=numpy.__version__,mujoco=mujoco.__version__,overlay=hashlib.sha256((S/'code/overlay.diff').read_bytes()).hexdigest())
    root=S/'raw/full'
    dst=root/key
    dst.mkdir(parents=True,exist_ok=True)
    f=dst/'settings.json'
    if f.exists():
        assert json.loads(f.read_text())==spec
        if (dst/'validation.json').exists():
            print('Already recorded',key)
            return
    else: rt.write_json(f,spec)
    orig=rt.compile_campaign
    def configure(request):
        plan,layout,world=orig(request)
        plan['devices']['planning']['audit_workers']=workers
        for _ in range(3-int(w)):
            plan=fallback_schedule(plan,plan['groups'][0],world)
        refresh_progress(world,plan)
        return plan,layout,world
    rt.compile_campaign=configure
    stats={'G':0,'C':0}
    def allocate(before,group,plan,*args,**kwargs):
        if group.get('batch_root')!='WORK-01':
            return planning.plan_group(before,group,plan,*args,**kwargs)
        shallow={**plan,'devices':{**plan['devices'],'planning':{**plan['devices']['planning'],
                 'max_preflights_per_group':int(g)-stats['G'],'max_layout_candidates':int(c)-stats['C']}}}
        try:
            route,decision=planning.plan_group(before,group,shallow,*args,**kwargs)
            stats['G']+=decision['preflights'];stats['C']+=decision['candidates']
            rt.write_json(dst/'budget.json',stats)
            return route,decision
        except Rejected as e:
            stats['G']+=e.details.get('preflights',0);stats['C']+=e.details.get('candidates',0)
            rt.write_json(dst/'budget.json',stats)
            raise
    rt.plan_group=allocate
    # For a fixed B2 working root the downstream release fallback still applies.
    rt.fallback_schedule=lambda plan,group,*a,**kw: None if group.get('batch_root')=='WORK-01' else fallback_schedule(plan,group,*a,**kw)
    result=run_case(root,key,{'layout_id':loc,'strategy':st},dst/'cache')
    if not result['passed']:
        assert result['status']=='failed' and result['checks']['event_replay'] and result['checks']['no_pending_intent']
        assert result['error']['reason'] in {'budget_exhausted','no_complete_skill_chain_within_candidate_model','no_geometric_layout_within_move_budget'},result['error']
if __name__=='__main__':
    for k in sys.argv[2:]:
        run(k,int(sys.argv[1]))
        # The runtime hooks are process-local. Separate process for each new configuration.
        break
