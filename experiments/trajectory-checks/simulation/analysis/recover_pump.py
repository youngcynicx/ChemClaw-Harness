"""Regenerate S07 and S08 from historical episodes identified by S01 and S02.
This entry point avoids the original manuscript directory as a dependency.
"""
from pathlib import Path
import sys,csv
D=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(D/'study/code'))
from anchors import table,save,recover
out=D/'paper/supplement'
if __name__=='__main__':
    if not __debug__:raise RuntimeError('Assertions must be enabled.')
    tasks=table(out/'S01_runs.csv');prior=table(out/'S02_samples.csv')
    anchors=[];paired=[]
    for row in tasks:
        if row['status']!='completed':continue
        task=row['case']
        path=(D.parent/row['path']).resolve(strict=True)
        assert (D.parent/'ChemClaw_Harness_v0.3.2').resolve() in path.parents
        v,w=recover(path,task,row['policy'],{x['sample']:x for x in prior if x['case']==task})
        anchors.extend(v);paired.extend(w)
    assert len(anchors)==504 and len(paired)==252
    for name,items in [('S07_pump_markers.csv',anchors),('S08_common_clock.csv',paired)]:
        path=out/name
        if '--compare' in sys.argv:
            prior_rows=table(path)
            actual=[{k:str(v) for k,v in z.items()} for z in items]
            assert prior_rows==actual, name
            print('Compared with',name,'and all fields agree.')
        else:
            assert not path.exists(), 'Use --compare for an existing set of tables.'
            save(path,items)
    print(len(anchors),'markers',len(paired),'matched parent records')

