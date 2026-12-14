"""Inspect the effect of elapsed planning on a fixed withdrawal sequence.
Outputs are conditional clock arithmetic. They are not hardware timing predictions.
All durations must be in seconds. The default inserts no extra time.
"""
from budget import read
import argparse, sys, math, statistics
from collections import defaultdict
def same(a,b):
    assert abs(float(a)-float(b))<=1e-6,(a,b)
def grouped(i):
    q=defaultdict(list)
    for t in read(i):q[t['case']].append(t)
    return q
def data():
    z=grouped(49);m=grouped(37);s=grouped(36);v=grouped(34)
    result={}
    for k in ('grid-B2-L0','grid-B2-P0'):
        chain=z[k]
        h=[x for x in m[k] if x['batch_root']=='CHAR-03']
        expect=['CHAR-03','CHAR-03.1','CHAR-03.2'] if k.endswith('L0') else ['CHAR-03']
        assert [r['group'] for r in h]==expect
        assert [r['outcome'] for r in h]==(['budget_exhausted','selected','selected'] if k.endswith('L0') else ['selected'])
        assert len(chain)==len(v[k])-255
        entry=float(v[k][254]['campaign_s']);t=entry
        plan={};draws={}
        for j,r in enumerate(chain,256):
            assert int(r['index'])==j
            same(t,r['start_s'])
            t+=float(r['duration_s'])
            same(t,r['end_s'])
            if r['batch'] not in plan:plan[r['batch']]=int(r['seq'])
            if r['draw']:
                assert r['draw'] not in draws
                draws[r['draw']]=(r['batch'],float(r['withdrawal_s']))
                row,=[e for e in s[k] if e['sample']==r['draw']]
                same(r['withdrawal_s'],row['draw_s'])
                assert float(row['start_s'])<entry
        assert list(plan)==expect[-len(plan):] and list(draws)==['S07','S08','S09']
        assert len(plan)==(2 if k.endswith('L0') else 1)
        for r in h:
            if r['outcome']=='selected':assert int(r['event'])<plan[r['group']]
        if k.endswith('L0'):
            assert draws['S07'][0]==draws['S08'][0]=='CHAR-03.1' and draws['S09'][0]=='CHAR-03.2'
            assert max(int(r['seq']) for r in chain if r['draw'] in ['S07','S08'])<int(h[-1]['event'])
        result[k]=(entry,draws,t)
    a,b=result.values()
    same(a[0],b[0])
    for x,y in zip(s['grid-B2-L0'],s['grid-B2-P0'],strict=True):
        assert x['sample']==y['sample']
        same(x['start_s'],y['start_s'])
        if x['sample'] not in a[1]:same(x['draw_s'],y['draw_s'])
    return a,b
def contrasts(before_pair=0,before_last=0,before_intact=0,trace=None):
    if not all(math.isfinite(x) and 0<=x<=1e9 for x in (before_pair,before_last,before_intact)):
        raise ValueError('Times must be finite and nonnegative (up to 10^9 s).')
    a,b=data() if trace is None else trace
    diff={j:((b[1][j][1]-a[1][j][1])+(before_intact-before_pair)-
             (before_last if a[1][j][0]=='CHAR-03.2' else 0)) for j in a[1]}
    diff['finish']=(b[2]-a[2])+(before_intact-before_pair)-before_last
    return diff
def work_width():
    requests={t['case']:t for t in read(13)}
    paths=grouped(14)
    clocks=grouped(16)
    intact='split-B1-P-3-360-16'
    result=[]
    for w in [2,1]:
        other=f'split-B1-P-{w}-360-16'
        shift=float(requests[other]['total_s'])-float(requests[intact]['total_s'])
        left,right=[paths[k][int(requests[k]['working_paths']):] for k in [intact,other]]
        assert len(left)==len(right)==311
        # Equal clock increments do not imply equal frame bytes.
        assert any(x['frames_sha256']!=y['frames_sha256'] for x,y in zip(left,right))
        for x,y in zip(left,right):
            assert x['kind']==y['kind']
            same(x['duration_s'],y['duration_s'])
            same(float(y['campaign_s'])-float(x['campaign_s']),shift)
        assert len(clocks[intact])==len(clocks[other])==9
        for i,j in zip(clocks[intact],clocks[other]):
            assert i['sample']==j['sample']
            for col in ['start_s','draw_s']:same(float(j[col])-float(i[col]),shift)
            same(i['delay_s'],j['delay_s'])
        result.append(shift)
    return result
def verify():
    trace=data();base=contrasts(trace=trace)
    assert [round(x,2) for x in base.values()]==[18.15,16.73,-161.91,-42.81]
    for k,x in base.items():
        for z in (0,25.5,127):
            threshold=(z if k in ('finish','S09') else 0)-x
            same(contrasts(max(-threshold,0),z,max(threshold,0),trace=trace)[k],0.)
    q=work_width()
    print('Grid fixed-tail changes (s)',{k:round(x,4) for k,x in base.items()})
    print('Split 2+1 and 1+1+1 shifts from preparing all three together (s)',[round(x,4) for x in q])
if __name__=='__main__':
    if not __debug__:raise RuntimeError('Assertions required.')
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--pair',type=float,default=0,help='All pauses through planning for S07/S08 in the divided program')
    p.add_argument('--last',type=float,default=0,help='Additional pause before the S09 child')
    p.add_argument('--intact',type=float,default=0,help='Pause before starting the unchanged three-vessel program')
    a=p.parse_args()
    verify()
    diffs=contrasts(a.pair,a.last,a.intact)
    print('With the specified pauses, intact minus divided (s)')
    for k,v in diffs.items():print(f'{k:10s} {v:+.6f}')
    print('Mean change in delay over all nine parents (s)',round(sum(diffs[k] for k in ('S07','S08','S09'))/9,6))

