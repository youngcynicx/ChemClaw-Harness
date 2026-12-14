"""Readback interruption tests on archived snapshots. No robot or simulator is driven.
An isolated temporary database compacts the state at an intent into one initial event.
Only the receipt condition changes between trials. Store original event keys and outcome hashes.
"""
from pathlib import Path
import sys,os,json,hashlib,logging,tempfile,copy,csv,collections,time,shutil
from anchors import read,sha,save
S=Path(__file__).resolve().parents[1];D=S.parent
sys.path.insert(0,str(S/'model/source'))
from chemclaw_v032.store import dumps,loads,replay
from chemclaw_v032.runtime import Runtime,compile_campaign
from chemclaw_v032.scheduling import fallback_schedule
logging.getLogger('chemclaw_v032.runtime').setLevel(logging.ERROR)
def digest(x):return sha(dumps(x).encode('utf-8'))
def signature(w):
    # Per-sample event indices change when the input prefix is compacted.
    k=('world_revision','done','inventory','device','vials','caps','modules','tips','progress','sim_time_s','campaign_time_s',
       'physical_time_s','phase','motion_checkpoint','active_group','scheduling','physical_state')
    data={z:w.get(z) for z in k}
    data['samples']={k:{key:v for key,v in vals.items() if key!='last_event_seq'} for k,vals in w['samples'].items()}
    return digest(data)
def test(p,plan,lay,w,nextw,x,case,mode,receipt):
    rid=w['run_id'];txn=x['transaction_id'];intent=receipt['intent'];st=intent['step'];sid=x['step_id']
    assert intent['transaction_id']==txn and intent['event_seq']==x['seq']-1 and st['id']==sid and sid not in w['done']
    actual=mode=='valid'
    with tempfile.TemporaryDirectory(dir=D/'tmp',prefix='readback_') as tmp:
        target=Path(tmp).resolve()
        assert target.parent==(D/'tmp').resolve() and target.name.startswith('readback_')
        rt=Runtime(target)
        initial=copy.deepcopy(w);initial['last_event_seq']=0
        rt.store.create('fixture',{'strategy':case},plan,lay,initial)
        with rt.store.write() as db:
            db.execute('INSERT INTO intents VALUES (?,?,?,?,?,?)',(rid,txn,sid,intent['attempt'],dumps({k:v for k,v in intent.items() if k!='event_seq'}),'pending'))
        folder=rt.run_dir(rid)
        if mode!='missing':
            (folder/'receipts').mkdir(parents=True)
            data=copy.deepcopy(receipt)
            if mode=='tx_mismatch':data['intent']['transaction_id']='different-transaction'
            if mode=='bad_digest':data['trajectory_sha256']='0'*64
            if mode in ('valid','bad_digest') and receipt['trajectory']:
                rel=Path(receipt['trajectory'])
                assert rel.parts==('trajectories',txn+'.json.gz')
                (folder/'trajectories').mkdir()
                shutil.copyfile(p/rel,folder/rel)
            (folder/'receipts'/(txn+'.json')).write_text(dumps(data),encoding='utf8')
        r=Runtime(target)
        assert r.store.pending(rid)
        first=r._recover_intent(rid,plan,lay)
        after=r.store.snapshot(rid);ev=r.store.events(rid)['events']
        again=Runtime(target);second=again._recover_intent(rid,plan,lay)
        fresh=again.store.snapshot(rid);events=again.store.events(rid)['events']
        assert second and after==fresh and ev==events and replay(ev)==after and again.store.pending(rid) is None
        assert first==actual,(case,x['seq'],mode)
        n=after['done'].count(sid)
        assert n==int(actual)
        if actual:
            assert signature(after)==signature(nextw),[k for k in nextw if after.get(k)!=nextw[k]]
            outcome='one_commit'
        else:
            assert after['status']=='stopped' and after['physical_state']=='unknown'
            assert all(after[k]==w[k] for k in ('done','inventory','vials','caps','modules','samples','world_revision','campaign_time_s','motion_checkpoint'))
            outcome='stop_unknown'
        return dict(case=case,source_run=rid,event=x['seq'],transaction_id=txn,step=sid,kind=st['kind'],motion=int(bool(receipt['trajectory'])),
                    condition=mode,first_return=int(first),commits=n,outcome=outcome,receipt_source_sha256=digest(receipt),
                    checked_state_sha256=signature(after),expected_after_sha256=signature(nextw),readback_sha256=receipt['trajectory_sha256'] or '',
                    second_call_no_change=1,ledger_check=1,event_replay=1)
def run(case,p):
    print('Replaying',case,p.name,flush=True)
    dest=S/'raw/recovery'/case;dest.mkdir(exist_ok=True,parents=True)
    b=[json.loads(l) for l in (p/'events.jsonl').open(encoding='utf8')]
    lay=read(p/'layout.json')
    if case=='grid-B2-r1':pl=compile_campaign(dict(layout_id='grid',strategy='B2'))[0]
    else:pl=read(p/'protocol.json')
    w={};results=[]
    for x in b:
        w.update(x['changes'])
        if x['kind']=='schedule.batch_replanned':
            g=next(g for g in pl['groups'] if g['id']==x['batch_id'])
            pl=fallback_schedule(pl,g,w)
            assert pl
        if x['kind']!='skill.intent':continue
        y=b[x['seq']]
        assert y['transaction_id']==x['transaction_id'] and y['kind'].endswith('.committed')
        nxt={**w,**y['changes']}
        q=dest/(str(y['seq']).zfill(5)+'.json')
        if q.exists():
            found=read(q)
            assert all(r['source_run']==p.name for r in found)
        else:
            receipt=read(p/'receipts'/(x['transaction_id']+'.json'))
            assert receipt['trajectory_sha256']==y.get('trajectory_sha256') and receipt['trajectory']==y.get('trajectory')
            found=[test(p,pl,lay,w,nxt,y,case,mode,receipt) for mode in (['valid','missing','tx_mismatch']+(['bad_digest'] if receipt['trajectory'] else []))]
            q.write_text(json.dumps(found,indent=1),encoding='utf8')
        results+=found
        if len(nxt['done'])%25==0:print(case,time.strftime('%T'), 'actions',len(nxt['done']),'tests',len(results),flush=True)
    assert pl==read(p/'protocol.json') and w==read(p/'final_world.json')
    assert len(results)==len(w['done'])*3+sum(bool(x.get('trajectory')) for x in b)
    save(dest/'readback.csv',results)
    print(case,'PASS',len(w['done']),len(results),collections.Counter(r['outcome'] for r in results),flush=True)
if __name__=='__main__':
    for tag in sys.argv[1:]:
        src=D.parent/'ChemClaw_Harness_v0.3.2/evidence/matrix'/tag if tag=='grid-B2-r1' else S/'raw/full'/tag
        run(tag,next((src/'runs').iterdir()))
