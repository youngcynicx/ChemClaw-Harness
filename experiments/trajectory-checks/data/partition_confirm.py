"""Reconcile the four extra applications with earlier, uncensored planning traces.

No simulator packages are required. An interrupted proposal is compared by
its index and remaining budget only. Its unobserved suffix is not a verdict.
"""
from budget import read
from collections import defaultdict
import math
if not __debug__:raise RuntimeError('Run without Python optimizations.')
def by_case(rows):
    groups=defaultdict(list)
    for t in rows:groups[t['case']].append(t)
    return groups
def verify():
    settings=[('L',3),('L',2),('L',1),('P',2)]
    targets={t['targets_sha256'] for t in read(59)}
    assert len(targets)==1
    projects={t['key']:t for t in read(18)}
    candidates=read(19);selected=read(21)
    observed={t['case']:t for t in read(82)}
    paths,marks,clocks,ledger=[by_case(read(i)) for i in (83,84,85,86)]
    assert set(observed)==set(ledger) and len(observed)==4
    assert set(paths)<=observed.keys() and set(marks)==set(clocks)<=observed.keys()
    assert len({t['run_id'] for t in observed.values()})==4
    assert set(observed).isdisjoint({t['case'] for t in read(59)})
    for loc in ['perm_3120','perm_3210']:
        for w,amt in [(3,[144,130,65]),(2,[239,96,67]),(1,[134,54,71])]:
            r=[t for t in candidates if t['key']==f'main-{loc}-B1-{w}-L']
            assert [sum(int(t['G_inc']) for t in a) for a in [r[:5],r[5:7],r[7:]]]==amt
            assert all(t['outcome']=='selected' for t in r[7:])
            assert all(t['outcome']=='audit' for t in r[5:7])
            if w==3:
                assert all(t['step']=='WORK-01-27-dispense' and t['outcome']=='generation' and t['A_inc']=='0' for t in r[:5])
            else:assert all(t['outcome']=='audit' and t['kind'] in ('open_vial','relocate_module') for t in r[:5])
    for rule,w in settings:
        case=f'perm_3120-B1-{rule}-{w}-360-16'
        key=f'main-perm_3120-B1-{w}-{rule}'
        z=observed[case];base=projects[key]
        assert (z['layout'],z['policy'],z['gate'],z['work_width'],z['limit_G'],z['limit_C'])==('perm_3120','B1',rule,str(w),'360','16')
        assert z['targets_sha256'] in targets
        assert z['first_members']=='+'.join(['W32','W64','W80'][:w])
        assert int(z['first_operations'])=={1:25,2:46,3:63}[w]
        if w==3:assert (z['operation_27'],z['vial_27'])==('dispense','V-W80')
        if w==2:assert z['operation_27']=='aspirate'
        assert z['replay_exact']==z['liquid_conserved']=='1' and z['pending']=='0'
        prior=[t for t in candidates if t['key']==key]
        direct=ledger[case]
        assert len(direct)==int(z['work_C']) and int(z['work_G'])==min(int(base['G']),360)
        assert direct[-1]['G']==z['work_G']
        prefix=0;last=0
        for u,t in zip(direct,prior[:len(direct)],strict=True):
            assert all(u[k]==t[k] for k in ('C','child','group','local'))
            assert int(u['event'])>last and u['run_id']==z['run_id']
            last=int(u['event'])
            if int(t['G'])>360:
                assert rule=='L' and w==2 and prefix==335 and u['G_inc']=='25'
                assert t['G_inc']=='48' and u['outcome']=='interrupted' and u['reason']=='budget_exhausted'
                assert int(u['C'])==8 and not u['step'] and not u['layout_M01_to_M05']
            else:
                assert u['outcome']==('selected' if t['outcome']=='selected' else 'rejected')
                assert all(u[k]==t[k] for k in ('G','G_inc','reason','step','kind','moves','layout_M01_to_M05')),(u,t)
            prefix+=int(u['G_inc'])
            assert prefix==int(u['G'])
        work=[q for q in paths[case] if q['step'].startswith('WORK-01')]
        plan=[q for q in selected if q['key']==key]
        assert len(paths[case])==int(z['paths']) and len(work)==int(z['working_paths'])
        if base['within_360_16']=='1':
            assert z['work_complete']=='1' and z['work_vials']=='3'
            assert len(direct)==len(prior) and len(work)==len(plan)
            for x,y in zip(work,plan,strict=True):
                assert x['step']==y['step'] and x['preflight_sha256']==y['preflight_sha256']
                assert abs(float(x['duration_s'])-float(y['duration_s']))<1e-6
        else:
            assert not paths[case] and not z['first_motion_seq'] and z['work_vials']==z['work_complete']=='0'
        if z['status']=='completed':
            assert len(marks[case])==18 and len(clocks[case])==9 and z['archives']=='18'
            assert abs(sum(float(x['duration_s']) for x in paths[case])+float(z['prefix_wait_s'])-float(z['total_s']))<1e-6
        else:assert not marks[case] and not clocks[case] and not z['total_s'] and z['reason']
        print(case, 'extended',base['G'],'actual',z['work_G'],'applied in working groups',len(work),z['status'])
    two=[observed[f'perm_3120-B1-{g}-2-360-16'] for g in ('L','P')]
    assert all(two[0][k]==two[1][k] for k in ('first_group_sha256','first_steps_sha256'))
    return observed
if __name__=='__main__':verify()

