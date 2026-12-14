"""Retain all direct decisions and generated motion fingerprints on held-out required-rack settings."""
from opening_trials import D,O,rules
from sparse_post import collect
from anchors import save,read
import sys
def produce(partial=False):
    runs=[];cases=[];calls=[]
    for loc in sorted(read(D/'tests.json')):
        for rule in rules:
            p=D/'raw/roots'/f'opening-{loc}-B1-3-{rule}.json'
            if partial and not p.is_file():continue
            r,c,t=collect(p,D)
            assert r['series']=='opening' and r['layout']==loc and r['gate']==rule
            r['extra_positions']={'S':'1 2 3','S4':'1 2 3 4','P':'m+1','H':'1 to m+1','E':'each'}[rule]
            runs.append(r);cases+=c;calls+=t
    if not partial:assert len(runs)==40
    dest=D/'probes' if partial else O
    for title,rows in [('S79_opening_searches',runs),('S80_opening_candidates',cases),('S81_opening_calls',calls)]:
        if rows:save(dest/(title+'.csv'),rows)
    print('Required-rack campaign projections',len(runs),'searches,',len(cases),'candidates,',len(calls),'attempts.')
if __name__=='__main__':produce('--partial' in sys.argv)

