"""Within-request memory of exact failed relocation prefixes.
Reconstruct from S18-S20 with no use of outcomes that the selected rule has not yet
encountered. The eager records only check each proposed removal after the fact.
S71 is reconstructed. S72 contains four actual planner searches on Split.
"""
from pathlib import Path
import sys, csv, collections, json, hashlib
from budget import read
D=Path(__file__).resolve().parent
def normalize(tab):
    return [{k:str(v) for k,v in r.items()} for r in tab]
def digest(o):
    return hashlib.sha256(json.dumps(o,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
def calculate():
    q={x['key']:x for x in read(18) if x['series'] in ('main','alt') and x['width']=='3'}
    assert len(q)==136 and {x['planned'] for x in q.values()}=={'1'}
    cs=collections.defaultdict(list);ts=collections.defaultdict(list)
    for x in read(19):
        if x['key'] in q:cs[x['key']].append(x)
    for x in read(20):
        if x['key'] in q:ts[x['key'],int(x['C'])].append(x)
    def seq(k,i,n):
        v=ts[k,i][:n]
        assert len(v)==n and [int(r['position']) for r in v]==list(range(1,n+1))
        return [(t['step'],t['preflight_sha256'],t['passed']) for t in v]
    summary=[];direct=[]
    for key,a in sorted(q.items()):
        loc=a['layout'];g=a['gate'];e='alt-'+loc+'-B1-3-E'
        blocked={};pruned=[];work=used=credit=0
        assert a['scene_sha256']==q[e]['scene_sha256'] and a['program_sha256']==q[e]['program_sha256']
        for i,c in enumerate(cs[key],1):
            assert i==int(c['C'])
            moves=tuple(c['moves'].split())
            cost=int(c['G_inc']);n=int(c['A_inc'])
            status=c['outcome']
            assert status in ('audit','generation','selected')
            matches=[m for m in blocked if moves[:len(m)]==m]
            # Only failed *relocations* the same rule saw earlier qualify.
            if matches:
                move,=matches
                j=blocked[move];p=len(move)
                assert j<i and status!='selected'
                # Test the decision using E here, after deciding to omit this candidate.
                assert tuple(cs[e][i-1]['moves'].split())==moves
                prev=seq(key,j,p)
                assert prev==seq(e,i,p) and prev[-1][-1]=='0'
                assert [t[-1] for t in prev[:-1]]==['1']*(p-1)
                if n:assert prev==seq(key,i,p)
                pruned.append((i,j,p))
                cost=n=0;status='prefix'
            else:
                j=p=''
                credit+=min(len(moves),cost)
                if status=='audit' and c['kind']=='relocate_module':
                    assert 1<=n<=len(moves)
                    assert seq(key,i,n)[-1][-1]=='0'
                    blocked[moves[:n]]=i
            work+=cost;used+=n
            if loc=='split':
                direct.append(dict(layout=loc,gate=g,C=i,moves=c['moves'],outcome=status,from_C=j,position=p,
                                   G_inc=cost,A_inc=n,G=work,A=used,
                                   prefix_sha256=a['prefix_sha256'] if status=='selected' else '',
                                   calls_sha256=digest([]) if matches else c['calls_sha256'],
                                   audits_sha256=digest([]) if matches else c['audits_sha256'],
                                   scene_sha256=a['scene_sha256'],program_sha256=a['program_sha256']))
        assert len(cs[key])==int(a['C']) and cs[key][-1]['outcome']=='selected'
        assert work==int(a['G'])-sum(int(cs[key][i-1]['G_inc']) for i,j,p in pruned)
        summary.append(dict(key=key,layout=loc,gate=g,C=a['C'],G_original=a['G'],A_original=a['A'],
            G=work,A=used,records=len(blocked),omitted=len(pruned),
            skip_rank_source_length=' '.join(f'{i}/{j}/{p}' for i,j,p in pruned),
            remaining_relocation_calls=credit,non_relocation_calls=work-credit,
            within_360_16=int(work<=360 and int(a['C'])<=16),prefix_sha256=a['prefix_sha256']))
    return normalize(summary),normalize(sorted(direct,key=lambda a:(a['gate'],a['C'])))
def verify(write=False,preview=False):
    a,b=calculate()
    for g in 'LRPE':
        z=[r for r in a if r['gate']==g];assert len(z)==34
        row,=[t for t in z if t['layout']=='split']
        print(g,'complete by 360 calls',sum(int(t['within_360_16']) for t in z),
              'removed',sum(int(t['omitted']) for t in z),'Split',
              *(row[k] for k in ('G','A','non_relocation_calls','skip_rank_source_length')))
    if preview:return
    c=read(72)
    assert len(c)==len(b)==52 and len({z['overlay_sha256'] for z in c})==1
    for t,v in zip(b,sorted(c,key=lambda a:(a['gate'],int(a['C'])))):
        assert all(v[k]==u for k,u in t.items()),(t,v)
    if write:
        with (D/'S71_prefix_memory.csv').open('w',encoding='utf8',newline='') as f:
            w=csv.DictWriter(f,fieldnames=a[0].keys());w.writeheader();w.writerows(a)
    assert read(71)==a
    print('Reconstructed 136 fixed orders and checked all 52 direct proposals.')
if __name__=='__main__':
    if not __debug__:raise RuntimeError('Assertions required.')
    verify('--write' in sys.argv,'--preview' in sys.argv)

