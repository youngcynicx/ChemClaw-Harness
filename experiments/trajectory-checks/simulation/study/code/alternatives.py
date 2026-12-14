"""Independent checking after moves alone or every skill, plus balanced warm-cache runs."""
from roots import S,T,case,queue,note
import json,gc,sys
def ready(loc):return all((T/f'main-{loc}-B1-3-{g}.json').is_file() for g in 'PL')
def reread(tag,loc,g):return json.loads((T/f'{tag}-{loc}-B1-3-{g}.json').read_bytes())
def alt(l):
    assert ready(l)
    for g in 'RE':
        case(l,3,g,tag='alt')
        gc.collect()
def timings():
    # Four balanced positions and all predecessor pairs (Williams design).
    for loc in ('split','grid','services'):
        alt(loc)
        for i,order in enumerate(('LPER','PRLE','REPL','ELRP')):
            for g in order:
                tag='warm'+str(i+1)
                case(loc,3,g,tag=tag)
                a=reread(tag,loc,g);b=reread('main' if g in 'PL' else 'alt',loc,g)
                assert all(a[k]==b[k] for k in ['scene','plan_hash','prefix_hash','G','C','success'])
                assert all(c['hit'] for q in a['groups'] for c in q['audits'])
                gc.collect()
    note('Warm repeats verified')
def extra():
    for l,w,_,_ in queue('primary'):
        if ready(l):alt(l)
        else:note('pending main',l)
if __name__=='__main__':
    if 'timing' in sys.argv:timings()
    if 'extra' in sys.argv:extra()
