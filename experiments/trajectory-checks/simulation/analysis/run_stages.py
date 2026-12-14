"""Explicit offline reproduction order in a fresh workspace created by create_lab.py.
No simulation starts without --run and a matching stage name. The default is a dry run.
"""
from pathlib import Path
import argparse,json,os,subprocess,sys,time
D=Path(__file__).resolve().parents[1]
study='study/code/'
data='paper/supplement/'
def sequence():
    cases=['split-B1-L-3-1080-16','split-B1-P-3-360-16','split-B1-L-1-360-16','split-B2-L-3-1080-48',
           'split-B1-L-3-360-16','split-B1-L-2-360-16','split-B1-P-1-360-16','split-B1-P-2-360-16']
    steps={}
    steps['model']=['prepare.py']
    steps['roots']=['roots.py 4 primary width expand','alternatives.py extra timing','b2.py','summarize.py --partial']
    steps['prefix']=['prefix_control.py setup run post',data+'prefix_memory.py --write']
    steps['profile']=['resources.py','repeat_pool.py']
    steps['order']=['ordering.py',data+'order_count.py --write','cadence.py --controls',data+'cadence_replay.py --write',data+'position_fit.py --write']
    steps['slots']=['sparse_trials.py prepare','sparse_trials.py probe','sparse_trials.py run 2','sparse_post.py','extension.py',data+'slot_check.py']
    steps['opening']=['opening_trials.py prepare probe','opening_trials.py run 2','opening_post.py',data+'opening_check.py']
    steps['longer']=['opening_extended.py run join 3',data+'longer_check.py']
    steps['equal']=['equal_checks.py']
    steps['full']=['full.py 3 '+c for c in cases]+['full_post.py '+' '.join(cases)]
    steps['density']=['density.py','density.py --geometry','menu_gap.py',data+'geometry.py --write','reaudit.py all']
    steps['additional']=['positive.py trial','positive.py dense','positive.py post','technical.py --positive',data+'support.py']
    steps['intervals']=['opening_intervals.py',data+'interval_bounds.py --write','interval_local.py']
    steps['transfer']=['port41.py','transfer.py']
    steps['handoff']=['handoff.py prepare','handoff.py search','handoff.py history','handoff.py join']
    steps['historical']=['analysis/recover_pump.py','ledger.py','guard.py','guard.py --recheck',
                          'recovery.py grid-B2-r1','recovery.py split-B1-P-3-360-16','summarize.py']
    steps['integrated']=['checkpoints.py','integrated.py','integrated_post.py archive process final','grid_tail.py',data+'clock_effects.py --write','group_index.py']
    steps['contrast']=['full.py 3 perm_3120-B1-'+g+'-'+w+'-360-16' for g,w in ('L3','L2','L1','P2')]+[
              'partition_execution.py check L3 L2 L1 P2','partition_execution.py join',data+'partition_confirm.py']
    steps['capacity']=['capacity.py trial 16','capacity.py trial 44','capacity.py check 16 44','capacity.py join',data+'capacity_check.py']
    steps['late']=['gap_late.py trial','gap_post.py',data+'gap_verify.py']
    steps['finer']=['linked_density.py all 1','linked_density.py join']
    steps['waiting']=[data+'grid_timer.py --out study/raw/final_clock --pairs 1 2 3 4 5 6 7 8 9 10',
                      data+'grid_timer.py --out study/raw/final_clock --combine',
                      data+'grid_wait.py --install study/raw/final_clock/S100_final_search_times.csv']
    steps['check']=[data+'recompute.py']
    return {name:[(s if '/' in s.split(' ')[0] else study+s).split(' ') for s in v] for name,v in steps.items()}
requires={
 'model':(), 'roots':('model',), 'prefix':('roots',), 'profile':('roots',), 'order':('roots',),
 'slots':('order',), 'opening':('slots',), 'longer':('opening',), 'equal':('profile','slots'), 'full':('model',), 'density':('full','order'), 'additional':('density',),
 'intervals':('additional',), 'transfer':('model',), 'handoff':('model',), 'historical':('transfer','roots','full'),
 'integrated':('historical','additional'), 'contrast':('integrated',), 'capacity':('longer','integrated'), 'late':('capacity','additional'), 'finer':('integrated',),
 'waiting':('integrated',),
 'check':('waiting','finer','equal','prefix','handoff','late','contrast','intervals')
}
def main():
    groups=sequence()
    assert list(groups)==list(requires) and all(list(groups).index(k)<list(groups).index(n) for n in groups for k in requires[n])
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--run',choices=list(groups),help='Execute one named stage in the newly provisioned study only.')
    arg=p.parse_args()
    if not arg.run:
        for name,commands in groups.items():
            print('\n'+name+' (after '+(', '.join(requires[name]) or 'staging')+')')
            for cmd in commands:print('   python -B',' '.join(cmd))
        return
    assert (D/'reference/SHA256SUMS.txt').is_file() and (D/'REPRODUCTION_WORKSPACE.txt').is_file()
    for f in ('tmp','study/logs','paper/supplement','study/derived'):
        assert (D/f).is_dir()
    log=D/'study/logs'/(arg.run+'.log')
    assert not log.exists(),'Do not mix repeated invocations in the same stage. Inspect the log first.'
    for name in requires[arg.run]:
        prev=D/'study/logs'/(name+'.log')
        assert prev.is_file() and prev.read_text(encoding='utf8').splitlines()[-1]=='Stage complete '+name, name+' has not been completed.'
    if arg.run=='model':
        assert not (D/'study/model').exists()
    else:assert (D/'study/model/source').is_dir()
    env=os.environ.copy()
    env.update(PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1',TEMP=str(D/'tmp'),TMP=str(D/'tmp'),
               OPENBLAS_NUM_THREADS='1',MKL_NUM_THREADS='1',OMP_NUM_THREADS='1')
    for key in ('PYTHONPATH','PYTHONHOME','CHEM_PREFIX','CHEM_DISTANCE'):env.pop(key,None)
    if arg.run=='transfer':assert (D.parent/'ChemClaw_Harness_v0.4.1/source').is_dir(), 'The transfer release is missing.'
    if arg.run=='historical':assert (D.parent/'ChemClaw_Harness_v0.3.2/evidence/matrix').is_dir(), 'Historical inputs are missing.'
    with log.open('x',encoding='utf8') as f:
        for args in groups[arg.run]:
            assert (D/args[0]).is_file(),args[0]
            print(time.asctime(),' '.join(args),flush=True)
            print(time.asctime(),' '.join(args),file=f,flush=True)
            r=subprocess.run([sys.executable,'-B','-X','utf8','-u']+args,check=False,env=env,cwd=D,
                             stdout=f,stderr=subprocess.STDOUT)
            if r.returncode:
                print('Process stopped. Inspect',log,flush=True);sys.exit(r.returncode)
        print('Stage complete',arg.run,file=f,flush=True)
        print('Stage complete',arg.run,flush=True)
if __name__=='__main__':
    if not __debug__:raise RuntimeError('Assertions must be enabled.')
    main()

