"""Separate generation spent on selected and rejected proposals after a change of group width.

Default: compare the original three-vial group with each smaller partition at
the full recorded horizon. Optionally show a layout or emit all differences as
CSV to stdout. A saved child is counted only as part of the complete request.
"""
from collections import Counter,defaultdict
import argparse,csv,sys
from budget import read,fits
if not __debug__:raise RuntimeError('Assertions are required.')
def route(row):return row['moves'],row['layout_M01_to_M05']
def primary(data,partial):
    summary={r['key']:r for r in data[18] if r['series']=='main'}
    assert len(summary)==sum(1 for r in data[18] if r['series']=='main')
    index=defaultdict(list)
    for r in data[19]:
        if r['key'] in summary:index[r['key']].append(r)
    selected=defaultdict(list)
    for r in data[21]:
        if r['key'] in summary:selected[r['key']].append(r)
    pairs={(r['layout'],int(r['width'])):r for r in data[22]}
    if not partial:assert len(pairs)==102 and len(summary)==204
    groups={}
    for key,item in sorted(summary.items()):
        loc,w,h=item['layout'],int(item['width']),item['gate']
        runs=index[key]
        assert len(runs)==int(item['C'])
        assert all(int(t['C'])==i for i,t in enumerate(runs,1))
        assert int(item['G'])==sum(int(t['G_inc']) for t in runs)
        if not partial or (loc,w) in pairs:
            assert pairs[loc,w][h+'_G']==item['G']
            assert pairs[loc,w][h+'_C']==item['C']
            assert (pairs[loc,w]['outcome_360'] in (['both','L_only'] if h=='L' else ['both','P_only']))==fits(item)
        chosen=[x for x in runs if x['outcome']=='selected']
        refused=[x for x in runs if x['outcome']!='selected']
        win=sum(int(x['G_inc']) for x in chosen)
        if item['planned']=='1':
            assert [int(t['child']) for t in chosen]==list(range(1,5-w))
            assert sum(len(t['members'].split('+')) for t in chosen)==3
            assert int(item['vials'])==3 and int(item['prefix_steps'])==win==len(selected[key])
            assert Counter(int(x['C']) for x in selected[key])==Counter({int(t['C']):int(t['G_inc']) for t in chosen})
        k=loc,h,w
        assert k not in groups
        groups[k]=dict(run=item,first=[t for t in runs if int(t['child'])==1],chosen=chosen,refused=refused,
                       only=sum(int(x['G_inc']) for x in refused),selected=win)
    return groups
def compare(g,partial=False):
    contrasts=[]
    for loc,h,w in sorted(g):
        if w==3:continue
        a,b=(g[loc,h,j] for j in (3,w))
        x,y=a['run'],b['run']
        assert x['scene_sha256']==y['scene_sha256'] and x['layout_sha256']==y['layout_sha256']
        assert (x['cap_G'],x['cap_C'])==(y['cap_G'],y['cap_C'])==('1080','16')
        paired=x['planned']==y['planned']=='1'
        same=[route(r) for r in a['first']]==[route(r) for r in b['first']]
        later=[t for t in b['refused'] if int(t['child'])>1]
        reject_cost=lambda t:[int(z['G_inc']) for z in t['refused']]
        selected_moves=lambda t:[p for r in t['chosen'] for p in r['moves'].split()]
        delta_used=b['selected']-a['selected']
        reduction=a['only']-b['only']
        dc=int(y['C'])-int(x['C'])
        assert int(y['G'])-int(x['G'])==delta_used-reduction
        contrasts.append(dict(layout=loc,rule=h,width=w,complete=int(paired),
            G_3=int(x['G']),G_small=int(y['G']),C_3=int(x['C']),C_small=int(y['C']),
            selected_3=a['selected'],selected_small=b['selected'],
            rejected_3=a['only'],rejected_small=b['only'],extra_selected=delta_used,
            saved_on_rejected=reduction,total_delta=delta_used-reduction,
            same_initial_list=int(same),same_selected_moves=int(selected_moves(a)==selected_moves(b)),
            later_rejections=len(later),same_rejected_cost_vector=int(reject_cost(a)==reject_cost(b)),
            fit_3=int(fits(x)),fit_small=int(fits(y)),acceptance_delta=int(fits(y))-int(fits(x))))
    if not partial:assert len(contrasts)==136 and sum(r['complete'] for r in contrasts)==136
    return contrasts
def compiled(data):
    runs={}
    for w in (3,2,1):
        k='split-B1-P-'+str(w)+'-360-16'
        rows=[r for r in data[59] if r['case']==k and r['root']=='WORK-01']
        assert len(rows)==4-w and all(r['steps']==r['completed_steps'] for r in rows)
        assert (' '.join(r['members'] for r in rows)).split()==['W32','W64','W80']
        totals=tuple(sum(int(r[c]) for r in rows) for c in ('steps','opens','closes','tip_count','aspirations','dispenses','mixes'))
        assert totals[3:]==(14,11,11,3)
        assert totals[1]==totals[2] and totals[0]==2*totals[1]+53
        assert totals[:3]=={3:(63,5,5),2:(65,6,6),1:(69,8,8)}[w]
        runs[w]=totals
    return runs
def report(rows,complete=True):
    groups=defaultdict(list)
    for r in rows:groups[r['rule'],r['width']].append(r)
    metrics={}
    for key,items in sorted(groups.items()):
        h,w=key
        gained=[r['layout'] for r in items if r['acceptance_delta']>0]
        lost=[r['layout'] for r in items if r['acceptance_delta']<0]
        metrics[key]=dict(complete=sum(t['complete'] for t in items),rescued=gained,lost=lost,
                          less=sum(r['saved_on_rejected']>0 for r in items),
                          less_total=sum(r['total_delta']<0 for r in items),
                          equal_total=sum(r['total_delta']==0 for r in items),
                          selected=sorted(set(r['extra_selected'] for r in items)))
        if complete:
            assert len(items)==34 and metrics[key]['complete']==34
            assert all(r['same_initial_list'] and r['same_selected_moves'] and not r['later_rejections'] for r in items)
            assert all(r['C_small']-r['C_3']==3-w for r in items)
            assert metrics[key]['selected']==[{1:6,2:2}[w]]
            if h=='P':
                assert all(r['same_rejected_cost_vector'] for r in items)
                assert not gained and not lost and all(r['fit_small'] for r in items)
    return metrics
def calculate(partial=False):
    records={n:read(n) for n in (18,19,21,22,59)}
    pairs=compare(primary(records,partial),partial)
    stats=report(pairs,not partial)
    counts=compiled(records)
    return pairs,stats,counts
def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--layout',help='Example: split or perm_2031')
    p.add_argument('--csv',action='store_true',help='Print the full records as CSV.')
    a=p.parse_args(argv)
    rows,stats,counts=calculate()
    selected=[r for r in rows if not a.layout or r['layout']==a.layout]
    if not selected:p.error('Unknown layout.')
    if a.csv:
        w=csv.DictWriter(sys.stdout,fieldnames=list(rows[0]),lineterminator='\n')
        w.writeheader();w.writerows(selected)
        return
    if a.layout:
        for r in selected:
            print(r['layout'],r['rule'],'width',r['width'],'| G',r['G_3'],'to',r['G_small'],
                  '| extra selected',r['extra_selected'],'| saved on rejected',r['saved_on_rejected'],
                  '| net change',r['total_delta'],'| fit',r['fit_3'],'to',r['fit_small'])
    else:
        print('Small partition minus the three-vial group. Limits of 360 calls and 16 entries.')
        for (rule,width),stat in sorted(stats.items()):print(rule,width,stat)
        print('Split P by width. Compiled steps, openings, closures, tips, aspirations, dispenses and mixes.')
        for w,v in counts.items():print(w,*v)
    print('Each width comparison uses matched layouts. The new partition changes the instructions.')
if __name__=='__main__':main()
