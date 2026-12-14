"""Check all three S79 refusals after extending the candidate list.
The extended searches retain the same five rules. No execution is implied.
"""
from budget import read
from cadence_replay import by
from opening_check import designs,verify_group,rules
if not __debug__:raise RuntimeError('Assertions required.')
def verify():
    rows,attempts,moves=[read(i) for i in (89,90,91)]
    short,first,initial=[read(i) for i in (79,80,81)]
    cases={t['layout'] for t in short if t['gate']=='E' and t['initial']=='passed' and t['planned']=='0'}
    assert len(rows)==len({t['key'] for t in rows})==15 and len(cases)==3
    assert {r['layout'] for r in rows}==cases and {r['key'] for r in rows}=={t['key'] for t in attempts}=={t['key'] for t in moves}
    assert len({t['overlay_sha256'] for t in rows+short})==1
    cs,obs=[by(z,'key') for z in (attempts,moves)]
    a,b=[by(z,'key') for z in (first,initial)]
    trials={}
    for d,menu in designs(read(78)):
        loc=d['layout']
        if loc not in cases:continue
        assert len(menu)==44
        result=verify_group(d,menu,[r for r in rows if r['layout']==loc],cs,obs,True,'whole',len(menu))
        for g,t in result.items():
            u,=[s for s in short if s['layout']==loc and s['gate']==g]
            assert u['planned']=='0' and u['C']=='16' and u['reason']=='budget_exhausted'
            assert int(t['C'])>16 and t['within_360_16']=='0'
            assert int(t['fits_360_full_list'])==int(t['planned']=='1' and int(t['G'])<=360)
            for before,after in [(a,cs),(b,obs)]:
                old=before[u['key']];new=after[t['key']]
                assert len(new)>len(old)
                for p,q in zip(old,new):
                    assert set(p)==set(q)
                    assert all(p[k]==q[k] for k in p if k not in ('key','hits','cache_hit')),(loc,g,p,q)
            if t['planned']=='0':
                assert t['C']==t['cap_C'] and t['reason']=='no_complete_skill_chain_within_candidate_model'
            else:assert int(t['prefix_steps'])==len(cs[t['key']][-1]['moves'].split())+63
        e=result['E'];h=result['H']
        assert all(z['planned']=='1' and z['C']=='33' and z['prefix_steps']=='67' for z in result.values())
        assert h['G']==result['S4']['G']==e['G']
        early=cs[e['key']];sparse=cs[result['S']['key']]
        assert early[12]['moves']=='M03>D1 M04>D4 M03>D2'
        assert early[32]['moves']==early[12]['moves']+' M01>D1'
        assert early[12]['outcome']=='generation' and early[12]['step']==('WORK-01-04-open_vial' if loc=='d0_xm30' else 'WORK-01-40-aspirate')
        steps=by(obs[e['key']],'C')
        assert [(t['step'],t['preflight_sha256']) for t in steps['13'][:3]]==[(t['step'],t['preflight_sha256']) for t in steps['33'][:3]]
        changed=[(t['C'],t['G_inc'],q['G_inc']) for t,q in zip(early,sparse,strict=True) if t['G_inc']!=q['G_inc']]
        assert changed==[('14','4','66'),('16','4','66')]
        assert all(early[j]['outcome']=='audit' and early[j]['step']=='WORK-01-01-open_vial' for j in (13,15))
        if loc=='d0_xp30':assert sparse[31]['G']=='355' and sparse[32]['G_inc']=='67'
        trials[loc]=result
    assert set(trials)==cases
    counts={g:sum(int(q[g]['fits_360_full_list']) for q in trials.values()) for g in rules}
    print('Extended order, first feasible within 360 if candidate limit lifted',counts)
    return trials,counts
if __name__=='__main__':verify()
