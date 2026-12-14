"""Evaluate each of the 44 executable placement proposals separately, then check four full orders.
Only the iterator supplied to plan_group changes. Candidate generation and validation remain untouched.
"""
from pathlib import Path
import json,os,sys,math,gc,collections,time
import roots
from roots import S,compile_campaign,digest,case
from anchors import read,save
from chemclaw_v032 import planning
from summarize import root
U=S/'raw/order';U.mkdir(exist_ok=True)
standard=roots.T;roots.T=U
out=S.parent/'paper/supplement'
native=planning.geometry_candidates
plan,layout,w=compile_campaign(dict(layout_id='split',strategy='B1'))
group=plan['groups'][0]
required=planning.required_modules(w,[s for s in plan['steps'] if s['id'] in group['step_ids']])
catalog=list(native(layout,w,required,4))
assert len(catalog)==44 and len({tuple(c.dock_by_module[m] for m in sorted(c.dock_by_module)) for c in catalog})==44
def travel(q):
    place=dict(layout['placements']);d=0
    for module,target in q.relocations:
        x,y=[layout['docks'][k]['xy_mm'] for k in (place[module],target)]
        d+=math.dist(x,y)
        place[module]=target
    assert place==q.dock_by_module
    return d
def proposal(i):return catalog[i-1]
def rank(indices):
    def ordered(*a,**kw):
        assert list(native(*a,**kw))==catalog
        for i in indices:yield proposal(i)
    return ordered
def command(tag,gate,indices,C):
    planning.geometry_candidates=rank(indices)
    case('split',3,gate,G=360,C=C,tag=tag)
    gc.collect()
    return read(U/f'{tag}-split-B1-3-{gate}.json')
def canonical(a):
    c=[]
    data=root(a,c,[],[])
    return data,c
def summarize_case(i,tag,gate,data,c):
    assert len(c)==data['C']==1 and data['G']<360
    r=c[0];q=proposal(i)
    assert r['layout_M01_to_M05']==''.join(q.dock_by_module[k][1:] for k in sorted(q.dock_by_module))
    assert bool(data['planned'])==(r['outcome']=='selected')
    return dict(candidate=i,gate=gate,moves=r['moves'],layout_M01_to_M05=r['layout_M01_to_M05'],travel_mm=travel(q),
                G=data['G'],A=data['A'],blocks=data['batches'],logical_poses=data['logical_poses'],
                accepted=data['planned'],outcome=r['outcome'],step=r['step'],kind=r['kind'],reason=r['reason'],
                calls_sha256=r['calls_sha256'],audits_sha256=r['audits_sha256'],
                accepted_sha256=data['prefix_sha256'] if data['planned'] else '',duration_s=data['prefix_duration_s'] if data['planned'] else '')
def full():
    measured={k:canonical(read(standard/f'main-split-B1-3-{k}.json')) for k in 'LP'}
    collection=[]
    for i in range(1,len(catalog)+1):
        tag=f'item{i:02d}'
        pair={}
        for gate in ('LP' if i%2 else 'PL'):
            a=command(tag,gate,[i],1)
            data,c=canonical(a);r=summarize_case(i,tag,gate,data,c)
            pair[gate]=r
            if i<=13:
                baseline=measured[gate][1][i-1]
                for k in ('G_inc','A_inc','batches','poses','outcome','step','kind','reason','moves','layout_M01_to_M05','calls_sha256','audits_sha256'):
                    assert c[0][k]==baseline[k],(i,gate,k,c[0][k],baseline[k])
            collection.append(r)
        x,y=pair['L'],pair['P']
        assert x['accepted']==y['accepted'] and x['accepted_sha256']==y['accepted_sha256'] and x['G']>=y['G'],(i,x,y)
        save(S/'derived/ordering_progress.csv',collection)
    save(out/'S41_placements.csv',collection)
    outcomes=[]
    original=list(range(1,len(catalog)+1))
    orders={'release':original,'reverse':original[::-1],'travel':sorted(original,key=lambda i:travel(proposal(i))),
            'lexical':sorted(original,key=lambda i:tuple(proposal(i).dock_by_module[k] for k in sorted(proposal(i).dock_by_module)))}
    for name,order in orders.items():
        for gate in 'LP':
            d={q['candidate']:q for q in collection if q['gate']==gate}
            a=command('order'+name,gate,order,16)
            data,c=canonical(a)
            predicted_C=0;predicted_G=0;choice=0
            for j in order[:16]:
                predicted_C+=1
                if predicted_G+d[j]['G']>360:predicted_G=360;break
                predicted_G+=d[j]['G']
                if d[j]['accepted']:choice=j;break
            assert bool(data['planned'])==bool(choice) and predicted_G==data['G'] and predicted_C==data['C'],(name,gate,choice,data)
            if choice:assert data['prefix_sha256']==d[choice]['accepted_sha256']
            for t in c:
                j=order[t['C']-1]
                if t['outcome']=='interrupted':continue
                assert d[j]['G']==t['G_inc'] and d[j]['audits_sha256']==t['audits_sha256']
            outcomes.append(dict(order=name,gate=gate,ranked_ids=' '.join(map(str,order)),G=data['G'],C=data['C'],A=data['A'],
                    accepted_candidate=choice or '',status=data['reason'],predicted_C=predicted_C,predicted_G=predicted_G,
                    selected_sha256=data['prefix_sha256'] if choice else ''))
    save(out/'S42_order_controls.csv',outcomes)
    print('Menu and actual order checks passed.',flush=True)
if __name__=='__main__':full()

