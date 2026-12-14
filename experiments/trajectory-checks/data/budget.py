"""Re-read a smaller budget from the recorded search prefixes in S18/S19.

Examples (standard library, Python 3.10 or later)
    python budget.py
    python budget.py --calls 100 --candidates 13 --layout split
    python budget.py --calls 1080 --width 1 --list

This does not run a robot, estimate CPU time or predict a solution beyond the observed prefix.
Only the three-vial workload as a whole counts as success.
"""
from pathlib import Path
import csv,collections,argparse,sys
D=Path(__file__).resolve().parent
def read(i):
    with next(D.glob(f'S{i:02d}_*.csv')).open(encoding='utf-8-sig',newline='') as f:return list(csv.DictReader(f))
def fits(a,G=360,C=16):
    if G>int(a['cap_G']) or C>int(a['cap_C']):raise ValueError('Requested horizon beyond recorded limits.')
    return int(a['planned'])==1 and int(a['G'])<=G and int(a['C'])<=C
def candidates(width=3,which=None):
    rows=[r for r in read(18) if r['series'] in ('main','alt') and int(r['width'])==width]
    return [r for r in rows if not which or r['layout']==which]
def main():
    p=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--calls',type=int,default=360)
    p.add_argument('--candidates',type=int,default=16)
    p.add_argument('--width',type=int,choices=(1,2,3),default=3)
    p.add_argument('--layout')
    p.add_argument('--list',action='store_true')
    a=p.parse_args()
    G=a.calls;C=a.candidates
    if not(1<=G<=1080 and 1<=C<=16):p.error('Use 1 to 1080 calls and 1 to 16 candidates.')
    rows=candidates(a.width,a.layout)
    if not rows:p.error('Unknown layout. Consult S18 for identifiers.')
    print(f'Bounded search at G <= {G}, C <= {C}, initial partition width {a.width}')
    for g in ('LRPE' if a.width==3 else 'LP'):
        items=[z for z in rows if z['gate']==g]
        print(f'{g}   {sum(fits(z,G,C) for z in items)}/{len(items)} complete workload plans')
    pairs=collections.defaultdict(dict)
    for z in rows:pairs[z['layout']][z['gate']]=z
    count=collections.Counter()
    for name in sorted(pairs):
        u=pairs[name]['L'];v=pairs[name]['P']
        status=('both' if fits(u,G,C) and fits(v,G,C) else 'P only' if fits(v,G,C) else 'L only' if fits(u,G,C) else 'neither')
        count[status]+=1
        if a.list or a.layout:
            label=lambda x:f"{x['G']}/{x['C']}" if x['planned']=='1' else 'no full plan in record'
            print(f"{name:17s} {status:8s}  L {label(u):>8s}  P {label(v):>8s}")
    print('Paired outcomes   '+'    '.join(f'{k} {count[k]}' for k in ('both','P only','L only','neither')))
    if a.layout:
        print('G/C at candidate termination in the extended searches')
        for g in ('LRPE' if a.width==3 else 'LP'):
            item=pairs[a.layout][g]
            q=[r for r in read(19) if r['key']==item['key']]
            print(g,'  '.join(r['G']+'/'+r['C']+('*' if r['outcome']=='selected' else '') for r in q))
        print('An asterisk marks selection for one child. Both limits apply across children.')
if __name__=='__main__':main()

