"""Rebuild the restricted search and calculate check schedules from L and E only.
This is an evaluation of stored step outcomes. It does not calculate robot geometry.
Python 3.10+, standard library. The default invocation is read-only.
"""
from pathlib import Path
from collections import Counter,defaultdict,deque
import csv,sys,math
from budget import read
D=Path(__file__).resolve().parent
if not __debug__:raise RuntimeError('Assertions required')
def by(rows,key):
    groups=defaultdict(list)
    for r in rows:groups[r[key]].append(r)
    return groups
def catalogue(docks):
    """Independent tuple-state enumeration. Return path of moves, placement and travel in mm."""
    points={r['dock']:tuple(float(r[k]) for k in ('x_mm','y_mm')) for r in docks if r['unavailable']=='0'}
    ops={r['dock'] for r in docks if r['role'] in ('operational','operation')}&points.keys()
    start={r['module']:r['dock'] for r in docks if r['module']}
    modules=sorted(start)
    needed={r['module'] for r in docks if r['required']=='1'}
    assert needed=={'M01','M03'} and len(modules)==5 and len(start)==len(set(start.values()))
    assert set(start.values())<points.keys()
    depth=int(docks[0]['move_cap'])
    source=tuple(start[m] for m in modules)
    frontier=deque([(source,(),0.)])
    seen={source}
    while frontier:
        state,moves,travel=frontier.popleft()
        missing={m for m,d in zip(modules,state) if m in needed and d not in ops}
        if not missing:
            yield (' '.join(moves),''.join(x[1:] for x in state),travel)
        if len(moves)==depth:continue
        empty=points.keys()-set(state)
        open_ops=empty&ops
        other=empty-ops
        children=[]
        for i,(m,at) in enumerate(zip(modules,state)):
            if m in needed:
                allowed=open_ops if (open_ops or missing) else other
            elif at in ops:
                allowed=other if other or missing else empty
            else:continue
            for target in allowed:
                length2=sum((u-v)**2 for u,v in zip(points[at],points[target]))
                children.append((int(m not in missing),length2,m,target,i))
        for _,length2,name,dock,i in sorted(children):
            successor=state[:i]+(dock,)+state[i+1:]
            if successor in seen:continue
            seen.add(successor)
            frontier.append((successor,moves+(name+'>'+dock,),travel+math.sqrt(length2)))
def recover_inputs(late,eager,checks,n_ops):
    """A late generator run determines its stopping call. E determines the first reachable audit failure."""
    assert late['moves']==eager['moves'] and late['layout_M01_to_M05']==eager['layout_M01_to_M05']
    assert late['outcome'] in ('generation','distance','audit','selected'),late
    m=len(late['moves'].split());n=n_ops+m
    if late['outcome']=='distance':
        assert eager['outcome']=='distance' and late['G_inc']==eager['G_inc']=='0'
        return m,n,0,None,[]
    f=int(late['G_inc']) if late['outcome']=='generation' else None
    if f is None:assert int(late['G_inc'])==n
    assert eager['outcome'] in ('generation','audit','selected')
    bad=int(eager['A_inc']) if eager['outcome']=='audit' else None
    assert len(checks)==int(eager['A_inc'])==(bad or (f-1 if f else n))
    assert all((r['passed']=='0')==(i==bad) for i,r in enumerate(checks,1))
    if f and bad:assert bad<f
    return m,n,f,bad,[int(t['base_poses'])+int(t['interpolated']) for t in checks]
def boundaries(rule,m,n):
    points={n}
    if rule=='P':points.add(m+1)
    elif rule=='R' and m:points.add(m)
    elif rule.startswith('F'):points.add(min(int(rule[1:]),n))
    elif rule=='E' or rule.startswith('Q'):
        leap=1 if rule=='E' else int(rule[1:])
        points.update(range(leap,n,leap))
    else:assert rule in ('R','L')
    return sorted(points)
def simulate(rule,one):
    m,n,f,bad,pose_counts=one
    if f==0:return (0,0,0,0,0,'distance')
    start=0;blocks=0;offered=0
    for end in boundaries(rule,m,n):
        if f and f<=end:return (f,start,blocks,offered,sum(pose_counts[:start]),'generation')
        blocks+=1;offered+=end-start
        if bad and bad<=end:return (end,bad,blocks,offered,sum(pose_counts[:bad]),'audit')
        start=end
    return (n,n,blocks,offered,sum(pose_counts),'selected')
def check(expected,measure,cc):
    for k,v in zip(('G_inc','A_inc','batches','poses'),[measure[i] for i in (0,1,2,4)]):
        assert int(expected[k])==v,(expected['key'],cc,k,expected[k],v)
    assert expected['outcome']==measure[-1]
def compare_sets(direct,derived):
    for k in ('G','C','A','blocks','offered','poses','planned','prefix_sha256','layout_sha256'):
        assert str(direct[k])==str(derived[k]),(direct,derived,k)
def main(write=False,partial=False):
    designs=by(read(44),'layout')
    menus={l:list(catalogue(docks)) for l,docks in designs.items()}
    menu=menus['split']
    assert len(designs)==34 and len(menu)==44
    if not partial or (D/'S41_placements.csv').is_file():
        for item in read(41):
            moves,lay,trip=menu[int(item['candidate'])-1]
            assert moves==item['moves'] and lay==item['layout_M01_to_M05']
            assert abs(float(item['travel_mm'])-trip)<1e-9
    mainruns={r['key']:r for r in read(18) if r['series'] in ('main','alt') and r['width']=='3'}
    traces=by((r for r in read(19) if r['key'] in mainruns),'key')
    inspections=defaultdict(list)
    for row in read(20):
        if row['key'] in mainruns:inspections[row['key'],row['C']].append(row)
    policies=list('LRPE')+[kind+str(i) for kind in 'FQ' for i in range(1,68)]
    result=[]
    for loc,settings in sorted(designs.items()):
        keys={g:('main' if g in 'LP' else 'alt')+'-'+loc+'-B1-3-'+g for g in 'LRPE'}
        if partial and not all(q in mainruns for q in keys.values()):continue
        baseline=mainruns[keys['L']]
        assert baseline['initial']=='passed' and baseline['layout_sha256']==settings[0]['layout_sha256']
        assert all(len(traces[k])==int(baseline['C']) for k in keys.values())
        population=[]
        for j,item in enumerate(traces[keys['L']]):
            move,place,_=menus[loc][j]
            assert (item['moves'],item['layout_M01_to_M05'])==(move,place),(loc,j)
            population.append(recover_inputs(item,traces[keys['E']][j],inspections[keys['E'],str(j+1)],int(settings[0]['operations'])))
        for rule in policies:
            z=[simulate(rule,k) for k in population]
            assert all(v[-1]!='selected' for v in z[:-1])
            planned=int(bool(z and z[-1][-1]=='selected'))
            assert planned==int(baseline['planned'])
            if rule in keys:
                for j,(measured,predicted) in enumerate(zip(traces[keys[rule]],z,strict=True),1):
                    check(measured,predicted,j)
            calls,audits,blocks,offered,poses=[sum(v[i] for v in z) for i in range(5)]
            assert calls<=1080 and len(z)<=16
            result.append(dict(layout=loc,rule=rule,G=calls,C=len(z),A=audits,blocks=blocks,offered=offered,poses=poses,
                planned=planned,within_360_16=int(bool(planned and calls<=360)),prefix_sha256=baseline['prefix_sha256'],
                layout_sha256=baseline['layout_sha256']))
    if not partial:assert len(result)==4692
    summary=by(result,'rule')
    if not partial or (D/'S46_cadence_controls.csv').is_file():
        data=read(46);assert len(data)==6
        for t in data:
            matches=[h for h in summary[t['rule']] if h['layout']==t['layout']]
            if partial and not matches:continue
            assert len(matches)==1
            compare_sets(t,matches[0])
    print('Reconstructed breadth-first placement lists for',len(designs),'layouts,',len(menu),'entries in Split.')
    print('Rules x layouts',len(result),'   G / A / blocks / fits 360')
    for k in ['L','R','P','E','F2','F3','F4','F5','Q2','Q3','Q4','Q5','Q8','Q16']:
        v=summary[k]
        print(k,*[sum(r[t] for r in v) for t in ('G','A','blocks','within_360_16')], 'Split',[(r['G'],r['A'],r['blocks']) for r in v if r['layout']=='split'])
    for family in 'FQ':
        print('First five settings by total G',sorted((sum(v['G'] for v in values),int(rule[1:])) for rule,values in summary.items() if rule.startswith(family))[:5])
    if partial:return result
    if write:
        with (D/'S45_cadence.csv').open('w',encoding='utf8',newline='') as out:
            w=csv.DictWriter(out,fieldnames=list(result[0]))
            w.writeheader();w.writerows(result)
    else:
        for r,v in zip(result,read(45),strict=True):assert {k:str(z) for k,z in r.items()}==v
    return result
if __name__=='__main__':main('--write' in sys.argv,'--partial' in sys.argv)

