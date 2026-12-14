"""Paired operational consequences of changing a search rule. No timestamps are imputed.
S50 pairs each treatment with its own layout's L0. S51 gives two definitions of prefix.
"""
import csv,statistics,math,sys
from pathlib import Path
from collections import defaultdict
from budget import read
D=Path(__file__).resolve().parent
def indexed(rows):
    m=defaultdict(list)
    for r in rows:m[r['case']].append(r)
    return m
def check(x,y):assert abs(float(x)-float(y))<=1e-6,(x,y)
def prefix(a,b,keys):
    n=0
    for x,y in zip(a,b):
        if any(x[k]!=y[k] for k in keys):break
        n+=1
    return n
def compare(k,base,other,x,y,paths,h):
    a=paths[base];b=paths[other]
    keys=['index','scene','duration_s','frames_sha256','preflight_sha256']
    p=prefix(a,b,keys)
    q=prefix(a,b,['step']+keys)
    assert p>=q==int(h['equal_prefix'])
    r=prefix(a,b,['campaign_s']+keys)
    assert r<=p
    sample_ids=sorted(x.keys()&y.keys())
    pairs=[]
    for j in sample_ids:
        a0=x[j];a1=y[j]
        start,draw,delay=[float(a1[z])-float(a0[z]) for z in ('start_s','draw_s','delay_s')]
        check(draw-start,delay)
        pairs.append(dict(layout=k,reference=base,alternative=other,sample=j,
                 start_change_s=start,draw_change_s=draw,delay_change_s=delay,
                 ref_delay_s=a0['delay_s'],alt_delay_s=a1['delay_s']))
    delta=[v['delay_change_s'] for v in pairs]
    summary=dict(layout=k,reference=base,alternative=other,ref_paths=len(a),alt_paths=len(b),
                 prefix_with_step=q,prefix_frames=p,prefix_frames_and_clock=r,
                 next_ref_step=a[p]['step'] if p<len(a) else '',next_alt_step=b[p]['step'] if p<len(b) else '',
                 paired_samples=len(pairs),earlier=sum(d < -1e-6 for d in delta),later=sum(d>1e-6 for d in delta),
                 unchanged=sum(abs(d)<=1e-6 for d in delta),
                 mean_delta_s=statistics.mean(delta) if delta else '',lowest_delta_s=min(delta,default=''),highest_delta_s=max(delta,default=''))
    return pairs,summary
def results(complete=True):
    cases={r['case']:r for r in read(33)}
    paths=indexed(read(34))
    actual=indexed(read(36))
    pairs=[];summaries=[]
    tails=indexed(read(49))
    h={(r['reference'],r['comparison']):r for r in read(38)}
    for case,chain in tails.items():
        reference=cases[case];p=paths[case]
        assert len(chain)==len(p)-255
        draws={r['sample']:r for r in actual[case]}
        for i,r in enumerate(chain):
            observed=p[int(r['index'])-1]
            assert i+256==int(r['index']) and all(r[k]==observed[k] for k in ['case','index','seq','step','kind','duration_s','frames_sha256'])
            check(r['end_s'],observed['campaign_s'])
            check(float(r['end_s'])-float(r['start_s']),r['duration_s'])
            check(chain[i-1]['end_s'] if i else p[254]['campaign_s'],r['start_s'])
            check(r['origin_s'],p[254]['campaign_s'])
            if r['draw']:
                check(r['withdrawal_s'],draws[r['draw']]['draw_s'])
                assert r['vial']=='V-'+r['draw'] and float(r['start_s'])<float(r['withdrawal_s'])<float(r['end_s'])
        assert [r['draw'] for r in chain if r['draw']]==['S07','S08','S09']
        check(chain[-1]['end_s'],reference['total_s'])
    if complete:assert len(tails)==4
    for loc in ('grid','services','split'):
        for tag in ('P0','L1','P1'):
            baseline=loc+'-B2-L0';other=loc+'-B2-'+tag
            if not complete and (baseline,other) not in h:continue
            x,y=[{r['sample']:r for r in actual[u]} for u in (baseline,other)]
            a,b=compare(loc,baseline,other,x,y,paths,h[baseline,other])
            if cases[baseline]['status']==cases[other]['status']=='completed':assert len(a)==9
            pairs+=a;summaries.append(b)
            print(other,'prefix with labels / frames / with time',b['prefix_with_step'],b['prefix_frames'],b['prefix_frames_and_clock'],
                  'delay change (s)',[round(r['delay_change_s'],3) for r in a])
            if other=='grid-B2-P0':
                assert b['prefix_with_step']==255 and b['prefix_frames']==b['prefix_frames_and_clock']==259
                assert tails[baseline][4]['vial']=='V-S07' and tails[other][4]['vial']=='V-C09'
                assert b['unchanged']==6 and (b['earlier'],b['later'])==(1,2)
                for r in a:check(r['start_change_s'],0)
    return pairs,summaries
def main(write=False,complete=True):
    for table0,title,n in zip(results(complete),['S50_parent_changes','S51_prefix_definitions'],[50,51]):
        if write:
            with (D/(title+'.csv')).open('w',newline='',encoding='utf8') as f:
                w=csv.DictWriter(f,fieldnames=table0[0]);w.writeheader();w.writerows(table0)
        for a,b in zip(table0,read(n),strict=True):assert {k:str(v) for k,v in a.items()}==b
if __name__=='__main__':main('--write' in sys.argv,'--partial' not in sys.argv)

