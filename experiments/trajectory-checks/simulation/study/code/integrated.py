"""Twelve full B2 simulations with native replacement and accounting across the whole campaign.
The actual planner receives the released per-search limits. The driver records failed and successful calls.
"""
import json,os,sys,time,gc,hashlib
from pathlib import Path
from checkpoints import S,V,overlay
from anchors import read,sha
from roots import digest
sys.path.insert(0,str(S/'model/tools'))
from chemclaw_v032 import runtime as rt,audit_workers as aw
from chemclaw_v032.protocol import Rejected
from run_validation import run_case
root=S/'raw/integrated';root.mkdir(exist_ok=True)
locations=['grid','split','services']
patterns=['L0','P0','L1','P1']
cache_sources=[V/'audit-cache',S/'raw/receipts',S/'raw/checkpoints/cache']
class Exact(aw.CandidateAudits):
    def _cached(self,h):
        f,x=super()._cached(h)
        if x is not None:
            receipts.append([f.stem,'local'])
            return f,x
        for i,p in enumerate(cache_sources):
            z=p/f.name
            if z.is_file():
                raw=z.read_bytes();x=json.loads(raw)
                assert x['namespace']==self.cache_namespace and x['dense_preflight_sha256']==h
                assert x['status'] in ('passed','failed')
                receipts.append([f.stem,i,sha(raw)])
                return f,x
        receipts.append([f.stem,'miss'])
        return f,None
origin=rt.compile_campaign
def setup(request):
    pl,lay,w=origin(request)
    pl['devices']['planning']['audit_workers']=1
    assert pl['devices']['planning']['max_preflights_per_group']==360 and pl['devices']['planning']['max_layout_candidates']==16
    return pl,lay,w
def execute(loc,method):
    global receipts
    gate,dist=method
    key=f'{loc}-B2-{method}'
    dst=root/key
    if (dst/'validation.json').is_file():
        old=read(dst/'settings.json')
        assert old['overlay']==delta
        return
    dst.mkdir(exist_ok=True)
    ledger=dst/'search'
    ledger.mkdir(exist_ok=True)
    os.environ['CHEM_PREFIX']=gate
    os.environ['CHEM_DISTANCE']=dist
    settings=dict(overlay=delta,layout=loc,gate=gate,distance=int(dist),strategy='B2',workers=1,
                  allow_fallback=True,per_search=[360,16],initial_cache='exact receipt lookup',model='0.3.2')
    if (dst/'settings.json').exists():assert read(dst/'settings.json')==settings
    rt.write_json(dst/'settings.json',settings)
    def instrument(before,group,plan,*args,**kw):
        global receipts
        a=plan['devices']['planning']
        assert a['max_preflights_per_group']==360 and a['max_layout_candidates']==16
        assert a['audit_workers']==1 and plan['campaign_schedule']['strategy']=='B2'
        idx=before['last_event_seq']
        receipts=[]
        def record(e,ok):
            r=e if ok else e.details
            row=dict(case=key,run_id=before['run_id'],event=idx,group=group['id'],batch_root=group['batch_root'],
                     width=plan['campaign_schedule']['batches'][group['batch_root']]['width'],
                     revision=before['world_revision'],committed=len(before['done']),G=r.get('preflights',0),C=r.get('candidates',0),
                     outcome='selected' if ok else e.reason,selected=int(ok),lookups=len(receipts),
                     hits=sum(y[1]!='miss' for y in receipts),inputs=digest([before,plan]))
            assert row['G']<=360 and row['C']<=16
            f=ledger/f'{idx:05d}.json'
            if f.exists():assert all(read(f)['row'][k]==row[k] for k in ('case','event','revision','G','C','outcome'))
            rt.write_json(f,dict(row=row,receipt_sources=receipts))
            print(time.strftime('%T'),key,group['id'],idx,row['G'],row['C'],row['outcome'],flush=True)
        try:
            route,decision=cp.plan_group(before,group,plan,*args,**kw)
        except Rejected as e:
            record(e,False)
            raise
        record(decision,True)
        return route,decision
    rt.plan_group=instrument
    r=run_case(root,key,dict(layout_id=loc,strategy='B2'),root/'cache')
    assert r['checks']['event_replay'] and r['checks']['no_pending_intent']
    if not r['passed']:print('Noncompletion',key,r['error'],flush=True)
if __name__=='__main__':
    cp,delta=overlay()
    aw.CandidateAudits=Exact
    rt.compile_campaign=setup
    for loc in locations:
        for method in patterns:
            if len(sys.argv)>1 and loc+'-'+method not in sys.argv[1:]:continue
            execute(loc,method);gc.collect()
    print('All requested B2 campaigns evaluated',flush=True)

