"""Choose fixed check positions for a collection of ordered candidate records.
The last boundary of each complete candidate is automatic. No simulator is needed.

Examples
  python -B choose_checks.py --cohort split --blocks 2
  python -B choose_checks.py --cohort all34 --positions 1 2 3
  python -B choose_checks.py --cohort d2_xm30 --positions 1 2 3
  python -B choose_checks.py --csv trials.csv --blocks 3 --json

CSV header: length,failed_generation,failed_check
Give the intended number of motions and one-based failure indices. Use an empty
field for no failure and failed_generation=0 for rejection before generation.
A failed check is the earliest negative verdict in a strictly eager replay.
A late replay supplies the generation failure even if an earlier check could
have stopped that attempt. Each row has unit weight. See README.md.
"""
import argparse,csv,itertools,json,sys
from pathlib import Path
from position_fit import examples_from_records,aggregate,sparse_positions,optimum
if not __debug__:raise RuntimeError('Run without -O or -OO.')

def load_csv(path):
    names=['length','failed_generation','failed_check']
    cases=[]
    with path.open('r',encoding='utf-8-sig',newline='') as f:
        rows=csv.reader(f,strict=True)
        if next(rows,None)!=names:
            raise ValueError('Expected the header '+','.join(names))
        for row in rows:
            loc=f'Line {rows.line_num}. '
            if len(row)!=3:raise ValueError(loc+'Expected three columns.')
            try:
                n,f,j=(int(s) if s.strip() else None for s in row)
            except ValueError:
                raise ValueError(loc+'Use integer indices or leave the field empty.') from None
            if n is None or n<1:raise ValueError(loc+'Length must be positive.')
            if f is not None and not 0<=f<=n:raise ValueError(loc+'Invalid generation index.')
            if j is not None and not (1<=j<=n and (f is None or j<f)):
                raise ValueError(loc+'A failed check must refer to an already generated motion.')
            cases.append((0,n,f,j,[]))
    if not cases:raise ValueError('Expected at least one record.')
    return cases

def evaluate(cases,blocks=None,positions=None):
    """Return in-sample sums only. Positions are common to all candidates."""
    nmax=max(a[1] for a in cases)
    necessary=sparse_positions(cases)
    if positions is not None:
        if len(positions)!=len(set(positions)) or any(k<=0 for k in positions):
            raise ValueError('Use distinct positive positions.')
        cuts=tuple(sorted(positions));mode='specified'
    elif blocks is None or blocks>=1+len(necessary):
        if blocks is not None:
            # With spare boundaries, the secondary criterion (A) can matter.
            # The union is sufficient and no additional cut can reduce A:
            # a candidate rejected by a check already stops at its first such check.
            # An earlier cut before a generation failure can only increase A.
            if blocks<=0:raise ValueError('The allowance must be positive.')
        cuts=necessary;mode='minimum sufficient set'
    else:
        if blocks<=0:raise ValueError('The allowance must be positive.')
        choice=next(itertools.islice(optimum(cases,nmax),blocks-1,blocks))
        g,a,b,n,cuts=choice
        assert aggregate(cuts,cases)[:3]==(g,a,b) and n==len(cuts)<blocks
        mode='optimal at the specified allowance'
    g,a,b,o,_=aggregate(cuts,cases)
    lower=sum(min(x for x in (n,f,j) if x is not None) for _,n,f,j,_ in cases)
    assert g>=lower and (g==lower)==set(necessary).issubset(cuts)
    assert 0<=b<=a<=o<=g
    return dict(candidates=len(cases),longest=nmax,mode=mode,block_allowance=blocks,
                positions=list(cuts),G=g,A=a,blocks=b,offered=o,E_G=lower,extra_G=g-lower,
                necessary_for_E=list(necessary))
def load_shifted():
    """Recover the complete prefixes from the eight additional settings in S60-S63."""
    from budget import read
    from cadence_replay import by,recover_inputs
    from collections import defaultdict
    candidates=by(read(62),'key')
    checks=defaultdict(list)
    runs=by(read(61),'layout')
    inputs={}
    for a in read(63):
        if a['passed']!='':checks[a['key'],a['C']].append(a)
    for x,settings in sorted(runs.items()):
        by_gate={r['gate']:r for r in settings}
        late,eager=(by_gate[h]['key'] for h in 'LE')
        assert len(by_gate)==5 and len({r['prefix_sha256'] for r in settings})==1
        rows=[recover_inputs(a,b,checks[eager,b['C']],63)
              for a,b in zip(candidates[late],candidates[eager],strict=True)]
        for gate,positions in [('L',()),('S',(1,2,3)),('F3',(3,)),('E',range(1,68))]:
            ref=by_gate[gate]
            assert aggregate(positions,rows)[:4]==tuple(int(ref[k]) for k in ('G','A','batches','offered'))
        inputs[x]=rows
    assert len(inputs)==8
    return inputs

SHIFTED=tuple(f'{name}_{axis}{direction}30' for name in ('d2','clamp') for axis in 'xy' for direction in 'mp')

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    src=p.add_mutually_exclusive_group()
    src.add_argument('--cohort',choices=('split','all34',*SHIFTED))
    src.add_argument('--csv',type=Path)
    rule=p.add_mutually_exclusive_group()
    rule.add_argument('--blocks',type=int,help='Maximum blocks per candidate, including the last block.')
    rule.add_argument('--positions',type=int,nargs='*',help='Extra positions to score. Leave list empty for L.')
    p.add_argument('--json',action='store_true')
    args=p.parse_args(argv)
    try:
        if args.cohort in SHIFTED:
            cases=load_shifted()[args.cohort]
        elif args.csv is None:
            ex=examples_from_records()
            cases=[z for k in sorted(ex) for z in ex[k]] if args.cohort=='all34' else ex['split']
        else:cases=load_csv(args.csv)
        r=evaluate(cases,args.blocks,args.positions)
    except (OSError,ValueError,csv.Error) as exc:p.error(str(exc))
    if args.json:print(json.dumps(r,sort_keys=True))
    else:
        fmt=lambda a:', '.join(map(str,a)) or 'none'
        print('Records',r['candidates'],'| longest candidate',r['longest'])
        print('Extra positions ('+r['mode']+')',fmt(r['positions']))
        print('Recorded sums',' '.join(f'{k}={r[k]}' for k in ['G','A','blocks','offered']))
        print('Minimum G',r['E_G'],'| excess G',r['extra_G'],'| required positions',fmt(r['necessary_for_E']))
        print('These costs apply to the supplied records only. No elapsed time or new path is predicted.')
if __name__=='__main__':main()

