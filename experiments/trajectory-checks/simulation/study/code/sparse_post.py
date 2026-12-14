"""Build the portable trace for all one-slot perturbations. No MuJoCo dependency."""
from pathlib import Path
from anchors import save,read,sha
from summarize import root,digest,S
from collections import Counter
import sys,itertools
D=S/'sparse';O=S.parent/'paper/supplement'
def collect(p,run_dir=D):
    a=read(p);key=a['key']
    assert a['overlay']==sha((run_dir/'code/overlay.diff').read_bytes())
    cases=[];gen=[]
    summary=root(a,cases,[],[])
    del summary['cohort']
    summary['extra_positions']='1 2 3' if a['gate']=='S' else ''
    if cases:
        x,=a['groups']
        assert x['group']=='WORK-01'
        b=x['blocks'];calls=x['generation'];audits=x['audits']
        u=v=t=0
        for c in cases:
            w=v+c['A_inc'];stop=u+c['G_inc']
            # The verifier records each nonempty request before inspecting its first item.
            sizes=[];seen=0;offered=[]
            while t<len(b) and b[t]['before']<w:
                assert b[t]['before']==v+seen
                count=b[t]['count'];t+=1
                assert count>0
                sizes.append(count)
                offered+=[len(sizes)]*count
                seen+=count
            assert len(offered)>=c['A_inc'] and len(offered)<=c['G_inc']
            if c['outcome']!='audit':assert len(offered)==c['A_inc']
            c.update(batches=len(sizes),offered=len(offered),block_sizes=' '.join(map(str,sizes)))
            for i,item in enumerate(calls[u:stop]):
                z=audits[v+i] if i<w-v else {}
                if z:
                    assert item['trace']==z['trace'] and item['step']==z['step']
                gen.append(dict(key=key,C=c['C'],position=i+1,G=u+i+1,step=item['step'],kind=item['kind'],
                           n_frames=item.get('frames',''),preflight_sha256=item.get('trace',''),
                           offered_block=offered[i] if i<len(offered) else '',passed=int(z['ok']) if z else '',
                           base_poses=z.get('n',''),interpolated=z.get('extra',''),cache_hit=int(z['hit']) if z else '',
                           duration_s=x['accepted'][i][2] if c['outcome']=='selected' else ''))
            u,v=stop,w
        assert t==len(b) and u==a['G'] and v==summary['A']
    summary.update(batches=sum(c['batches'] for c in cases),offered=sum(c['offered'] for c in cases))
    return summary,cases,gen
def main(partial=False):
    summary=[];candidates=[];steps=[]
    for loc in sorted(read(D/'tests.json')):
        for rule in ('L','P','E','S','F3'):
            p=D/'raw/roots'/f'slot-{loc}-B1-3-{rule}.json'
            if partial and not p.is_file():continue
            s,c,g=collect(p)
            print(loc,rule,s['initial'],s['reason'],s['G'],s['A'],s['batches'],s['C'])
            summary.append(s);candidates+=c;steps+=g
    if not partial:assert len(summary)==40
    dest=D/'probes' if partial else O
    for title,rows in [('S61_slot_searches',summary),('S62_slot_candidates',candidates),('S63_slot_calls',steps)]:
        if rows:save(dest/(title+'.csv'),rows)
    print('Recorded',len(summary),'searches,',len(candidates),'candidates,',len(steps),'attempts.')
if __name__=='__main__':main('--partial' in sys.argv)

