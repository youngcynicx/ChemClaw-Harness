"""Exercise scheduler membership and database replacement predicates. Local fixtures only."""
from pathlib import Path
import csv,sys,json,copy,tempfile,itertools,collections,hashlib
S=Path(__file__).resolve().parents[1];D=S.parent
sys.path.insert(0,str(S/'model/source'))
from chemclaw_v032.scheduling import fallback_schedule
from chemclaw_v032.runtime import compile_campaign,Runtime
from chemclaw_v032.store import replay,dumps
from chemclaw_v032.protocol import Rejected
from anchors import save,read
from collections import Counter
recheck='--recheck' in sys.argv
if recheck:
    from commit_test import install
    install()
def children(plan,root):return [g for g in plan['groups'] if g.get('batch_root')==root]
def itemset(plan,root):return {s for g in children(plan,root) for s in g['step_ids']}
def invariants(plan,new,root):
    oldids=itemset(plan,root);newids=itemset(new,root)
    a,b=(p['campaign_schedule']['batches'][root] for p in (plan,new))
    assert all(a[k]==b[k] for k in ('members','requires','tip_offset'))
    assert [m for g in children(new,root) for m in g['sample_ids']]==a['members']
    assert [g for g in plan['groups'] if g.get('batch_root')!=root]==[g for g in new['groups'] if g.get('batch_root')!=root]
    assert [s for s in plan['steps'] if s['id'] not in oldids]==[s for s in new['steps'] if s['id'] not in newids]
    assert plan['scientific_intents']==new['scientific_intents'] and plan['targets']==new['targets']
    assert len(set(x['id'] for x in new['steps']))==len(new['steps'])
    assert root+'-done' in newids
    def transfer(p):
        tot=Counter()
        for x in p['steps']:
            if x['kind']=='dispense':tot[(x['source_vial_id'],x['vial_id'],x['transfer_intent_id'])]+=x['volume_uL']
        return tot
    assert transfer(plan)==transfer(new)
    seen=set()
    for g in new['groups']:
        assert set(g['requires'])<=seen
        seen.update(g['step_ids'])
    tips=[s['tip_id'] for s in new['steps'] if s['kind']=='attach_tip']
    assert len(tips)==len(set(tips))
    assert max(int(t.split('-')[-1]) for t in tips)<=new['requirements']['tip_slots_reserved']
base,layout,world=compile_campaign(dict(layout_id='grid',strategy='B2'))
roots=list(base['campaign_schedule']['batches'])
assert len(roots)==7
tests=[]
for root in roots:
    p=base
    for width in (3,2,1):
        assert p['campaign_schedule']['batches'][root]['width']==width
        gs=children(p,root)
        same=sorted(itemset(p,root))
        cases=[('empty','')]+[('same_root',s) for s in same]+[('other_root',r+'-done') for r in roots if r!=root]+[('relocation',gs[0]['id']+'-layout-r0-1')]
        for requested in gs:
            for category,witness in cases:
                done=[witness] if witness else []
                out=fallback_schedule(p,requested,dict(done=done))
                oracle=category!='same_root'
                assert (out is not None)==oracle
                if out is not None:invariants(p,out,root)
                tests.append(dict(root=root,width=width,requested=requested['id'],case=category,witness=witness,
                                  expected_allow=int(oracle),actual_allow=int(out is not None),
                                  child_allow=int(not set(done)&set(requested['step_ids'])),global_allow=int(not done)))
        p=fallback_schedule(p,gs[0],dict(done=[]))
if not recheck:save(D/'paper/supplement/S09_membership.csv',tests)
print('Test vector',len(tests),Counter(t['case'] for t in tests),'child errors',sum(t['expected_allow']!=t['child_allow'] for t in tests),'global errors',sum(t['expected_allow']!=t['global_allow'] for t in tests))
# Real checkpoint replays and injected transaction conditions are explicitly distinguished.
v=D.parent/'ChemClaw_Harness_v0.3.2/evidence/matrix'
rows=[]
def dbtest(label,plan,layout,w,g,condition,expected,layer,seq):
    import uuid
    folder=S/'raw/guards'/str(uuid.uuid4())
    rid=w['run_id']; rt=Runtime(folder)
    snapshot=copy.deepcopy(w); snapshot['last_event_seq']=0
    if condition=='control':snapshot['control_requested']='stop'
    rt.store.create('fixture',{'strategy':'B2'},plan,layout,snapshot)
    before=rt.store.snapshot(rid);old=copy.deepcopy(plan)
    replacement=fallback_schedule(plan,g,before)
    normal=replacement is not None
    if layer=='store_only':
        # Force an otherwise blocked call. This bypass is not part of the runtime.
        replacement=fallback_schedule(plan,g,{'done':[]})
    if condition=='pending':
        st=next(s for s in plan['steps'] if s['id']==g['step_ids'][0])
        rt.store.mutate(rid,'fixture.running',lambda x:x.update(status='running'))
        rt.store.begin_step(rid,st,before['world_revision'])
    if condition=='stale_plan':old['schema']='unmatched_fixture_plan'
    now=rt.store.snapshot(rid)
    rev=now['world_revision']-int(condition=='stale_revision')
    observed='scheduler_block' if replacement is None else ''
    if replacement is not None:
        try:
            rt.store.replace_unstarted_schedule(rid,rev,old,replacement,g,dict(reason='fixture'))
            observed='allow'
        except Rejected as e:observed=e.reason
    final=rt.store.snapshot(rid); active=rt.store.definition(rid)[0];events=rt.store.events(rid)['events']
    assert replay(events)==final
    if observed=='allow':
        assert active==replacement and final['world_revision']==now['world_revision']+1
        assert all(now[k]==final[k] for k in ['done','inventory','samples','tips','vials','caps','modules','campaign_time_s','motion_checkpoint'])
        assert events[-1]['kind']=='schedule.batch_replanned'
        invariants(plan,active,g['batch_root'])
    else:
        assert final==now and active==plan
    if recheck and layer=='store_only' and label=='finished_sibling':
        expected='schedule_replacement_requires_unstarted_group'
    assert observed==expected,(label,condition,observed,expected)
    rows.append(dict(label=label,source_run=rid,after_event=seq,requested=g['id'],layer=layer,condition=condition,
                     done_count=len(now['done']),root_done_count=len(set(now['done'])&itemset(plan,g['batch_root'])),
                     child_done_count=len(set(now['done'])&set(g['step_ids'])),normal_admission=int(normal),
                     expected=expected,observed=observed,unchanged_assignments=1,replay_exact=1))
    if recheck and observed=='allow':
        # Repeat the exact request from the stale plan/revision after the first commit.
        try:rt.store.replace_unstarted_schedule(rid,rev,old,replacement,g,dict(reason='fixture'))
        except Rejected as exc:assert exc.reason=='schedule_replacement_requires_unstarted_group'
        else:raise AssertionError('A second write using a stale snapshot succeeded')
        assert rt.store.snapshot(rid)==final and rt.store.definition(rid)[0]==active
        assert rt.store.events(rid)['events']==events
        rows.append(dict(rows[-1],condition='repeat_after_commit',normal_admission='',
                         observed='stale_rejected',expected='stale_rejected'))
    return folder
for loc in ['grid','split']:
    folder=next((v/(loc+'-B2-r1')/'runs').iterdir())
    ev=[json.loads(l) for l in (folder/'events.jsonl').open(encoding='utf8')]
    pl,lay,_=compile_campaign(dict(layout_id=loc,strategy='B2'))
    if loc=='grid':
        for i,root,label,exp in [(52,'WORK-01','relocation_only','allow'),(54,'WORK-01','first_opening','scheduler_block'),(825,'CHAR-03','other_roots_done','allow')]:
            w=replay(ev[:i]);g=children(pl,root)[0]
            if label=='relocation_only':
                i=53;w=replay(ev[:i]);assert ev[i-1]['kind']=='layout.placed.committed'
            if label=='first_opening':
                i=next(e['seq'] for e in ev if e['kind']=='cap.parked.committed');w=replay(ev[:i])
            dbtest(label,pl,lay,w,g,'clean',exp,'combined',i)
            if label=='other_roots_done':
                assert ev[i]['kind']=='schedule.batch_replanned'
                for cond in ['pending','stale_revision','stale_plan','control']:
                    dbtest(label,pl,lay,w,g,cond,'control_pending' if cond=='control' else 'schedule_replacement_requires_unstarted_group','combined',i)
                assert fallback_schedule(pl,g,w)==read(folder/'protocol.json')
            if label=='first_opening':
                dbtest(label,pl,lay,w,g,'clean','schedule_replacement_requires_unstarted_group','store_only',i)
    else:
        for i in (25,55):
            assert ev[i]['kind']=='schedule.batch_replanned'
            w=replay(ev[:i]);g=children(pl,'WORK-01')[0]
            dbtest('unstarted_split',pl,lay,w,g,'clean','allow','combined',i)
            pl=fallback_schedule(pl,g,w)
        assert pl==read(folder/'protocol.json')
        for i,idx in [(168,1),(234,2)]:
            w=replay(ev[:i]);g=children(pl,'WORK-01')[idx]
            assert ev[i-1]['step_id'].endswith('-done') and set(w['done']).isdisjoint(g['step_ids'])
            dbtest('finished_sibling',pl,lay,w,g,'clean','scheduler_block','combined',i)
            dbtest('finished_sibling',pl,lay,w,g,'clean','allow','store_only',i)
save(D/'paper/supplement'/('S28_recheck.csv' if recheck else 'S10_transactions.csv'),rows)
for x in rows:print(x['label'],x['after_event'],x['condition'],x['layer'],x['observed'])
print('PASS transaction fixtures',len(rows))
