"""Forensic joins for new campaign attempts. Use only explicitly completed run directories."""
from pathlib import Path
import csv,sys,json,hashlib,gzip,statistics as st,collections,datetime as dt
from anchors import recover,save,read,sha,close,rng
S=Path(__file__).resolve().parents[1];D=S.parent
sys.path.insert(0,str(S/'model/source'))
from chemclaw_v032.store import replay
from chemclaw_v032.world import total
from chemclaw_v032.motion import trace_fingerprint
out=D/'paper/supplement';index=S/'derived/full';index.mkdir(exist_ok=True)
def inspect(key,integrated=False):
    root=S/'raw'/('integrated' if integrated else 'full')/key
    log=read(root/'validation.json');setting=read(root/'settings.json')
    ledger=[]
    if integrated:
        ledger=[read(p)['row'] for p in sorted((root/'search').glob('*.json'))]
        assert ledger and all(q['run_id']==log['run_id'] for q in ledger)
        subset=[q for q in ledger if q['batch_root']=='WORK-01']
        budget={k:sum(h[k] for h in subset) for k in ('G','C')}
        setting.update(work_width=3,work_G=360,work_C=16)
    else:budget=read(root/'budget.json')
    rid=log['run_id'];p=root/'runs'/rid
    b=[json.loads(l) for l in (p/'events.jsonl').open(encoding='utf8')]
    pl=read(p/'protocol.json');w=read(p/'final_world.json');rep=read(p/'report.json')
    assert len(b)==log['event_count']==w['last_event_seq']==rep['last_event_seq']
    assert w['status']==rep['status']==log['status'] and rep['run_id']==w['run_id']==rid
    assert replay(b)==w and log['checks']['no_pending_intent'] and total(w)==w['initial_liquid']
    assert all(e['seq']==i and e['run_id']==rid for i,e in enumerate(b,1))
    assert all(a['campaign_time_s']<=z['campaign_time_s'] for a,z in zip(b,b[1:]))
    assert setting['strategy']==pl['campaign_schedule']['strategy']==log['request']['strategy']
    targets={k:val['target'] for k,val in w['samples'].items()}
    assert targets==pl['targets']
    success=log['status']=='completed'
    assert log['passed']==success and (not success or all(log['checks'].values()))
    if success:assert w['progress']['samples_archived']==18 and w['verification']['passed']
    lookup={v['event_seq']:v for v in read(p/'audit.json')['applied']}
    traj=[e for e in b if e.get('trajectory')]
    assert len(lookup)==len(traj)==log['audited_paths']
    sub=(S/'derived/integrated' if integrated else index)/key;sub.mkdir(exist_ok=True,parents=True)
    paths=[]
    for i,e in enumerate(traj):
        seq=e['seq'];f=p/e['trajectory'];y=lookup[seq]
        assert y['trajectory']==e['trajectory'] and y['step_id']==e['step_id'] and y['audit']['status']==e['audit']['status']=='passed'
        recfile=p/'receipts'/(e['transaction_id']+'.json')
        rec=read(recfile);fp=rec['audit'].get('dense_preflight_sha256')
        assert rec['audit']==e['audit'] and rec['intent']['step']['id']==e['step_id']
        assert e['trajectory_sha256']==y['sha256']==rec['trajectory_sha256']
        raw=f.read_bytes();ch=sha(raw);assert ch==e['trajectory_sha256']
        tmp=sub/f'{seq:05d}.json'
        if tmp.is_file():
            item=read(tmp)
            assert item['compressed_sha256']==ch and item['run_id']==rid
        else:
            doc=json.loads(gzip.decompress(raw));frames=doc['frames']
            assert doc['transaction_id']==e['transaction_id'] and doc['run_id']==rid and doc['step_id']==e['step_id']
            assert doc['scene_sha256']==w['scene_sha256'] and doc['preflight']['status']=='passed'
            close(frames[-1]['t_s'],e['duration_s'])
            framehash=sha(json.dumps(frames,sort_keys=True,separators=(',',':'),allow_nan=False).encode())
            no_tcp=[{k:v for k,v in frm.items() if k!='tcp_readback'} for frm in frames]
            digest=trace_fingerprint(no_tcp)
            assert doc['preflight']['dense_preflight_sha256']==digest
            item=dict(case=key,run_id=rid,index=i+1,seq=seq,step=e['step_id'],kind=e['kind'],duration_s=e['duration_s'],
                      campaign_s=e['campaign_time_s'],frames=len(frames),scene=w['scene_sha256'],proof=e['audit']['applied_proof'],
                      compressed_sha256=ch,frames_sha256=framehash,preflight_sha256=digest,cache=int(bool(e['audit'].get('independent_cache_hit'))))
            tmp.write_text(json.dumps(item),encoding='utf8')
            if i%50==0:print(key,'frames checked through',i+1,flush=True)
        paths.append(item)
    movement=sum(e['duration_s'] for e in traj)
    jumps=sum(e['campaign_time_after_s']-e['campaign_time_before_s'] for e in b if e['kind']=='clock.advance')
    close(movement+jumps,w['campaign_time_s']);close(movement,w['physical_time_s'])
    close(sum(r['cache'] for r in paths),log['exact_audit_cache_hits'])
    starts=[e for e in b if e['kind']=='layout.planning' and e['group_id'].startswith('WORK-01')]
    accepted=[e for e in b if e['kind']=='layout.selected' and e['group_id'].startswith('WORK-01')]
    commits=[e for e in b if e.get('step_id')=='WORK-01-done' and e.get('trajectory')]
    if integrated:
        attempts=[e for e in b if e['kind']=='layout.planning']
        assert len(attempts)==len(ledger)
        for x,r in zip(attempts,ledger,strict=True):
            assert x['seq']==r['event']+1 and x['group_id']==r['group'] and r['C']<=16 and r['G']<=360
        for x,r in zip([e for e in b if e['kind']=='layout.selected'],[q for q in ledger if q['selected']],strict=True):
            assert x['group_id']==r['group'] and x['decision']['preflights']==r['G'] and x['decision']['candidates']==r['C']
    else:
        assert budget['G']<=setting['work_G'] and budget['C']<=setting['work_C']
    if commits and not integrated:
        assert sum(e['decision']['preflights'] for e in accepted)==budget['G'] and sum(e['decision']['candidates'] for e in accepted)==budget['C']
    def delta(first,last):return (dt.datetime.fromisoformat(last['wall_time_utc'].replace('Z','+00:00'))-dt.datetime.fromisoformat(first['wall_time_utc'].replace('Z','+00:00'))).total_seconds()
    summary=dict(case=key,run_id=rid,policy=setting['strategy'],gate=setting['gate'],work_width=setting['work_width'],
                 limit_G=setting['work_G'],limit_C=setting['work_C'],work_G=budget['G'],work_C=budget['C'],work_complete=int(bool(commits)),
                 events=len(b),status=w['status'],reason=(w.get('last_error') or {}).get('reason',''),
                 first_motion_seq=traj[0]['seq'] if traj else '',last_work_commit=commits[0]['seq'] if commits else '',
                 paths=len(traj),cache_hits=log['exact_audit_cache_hits'],archives=w['progress']['samples_archived'],
                 replacements=sum(e['kind']=='schedule.batch_replanned' for e in b),tips=sum(e['kind']=='tip.attached.committed' for e in b),
                 prefix_active_s=movement,prefix_wait_s=jumps,total_s=w['campaign_time_s'] if success else '',
                 planning_to_first_selection_wall_s=delta(starts[0],accepted[0]) if accepted else '',
                 full_invocation_wall_s=log['wall_seconds_for_invocation'],first_selection=accepted[0]['seq'] if accepted else '',
                 replay_exact=1,liquid_conserved=1,pending=0,settings_sha256=sha((root/'settings.json').read_bytes()))
    summary.update(protocol_done=w['progress']['completed_steps'],work_vials=w['progress']['work_completed'],
                   relocations=w['progress']['relocations'],last_applied_seq=traj[-1]['seq'] if traj else '',
                   working_paths=sum(t['step'].startswith('WORK-01') for t in paths),
                   archive_actions=sum(v['kind']=='skill.intent' for v in b)-len(paths))
    assert summary['protocol_done']+summary['relocations']==summary['paths']+summary['archive_actions']
    if integrated:
        summary.update(layout=setting['layout'],D=setting['distance'],G_total=sum(q['G'] for q in ledger),
                       C_total=sum(q['C'] for q in ledger),attempts=len(ledger),
                       replaced=' '.join(e['batch_id'] for e in b if e['kind']=='schedule.batch_replanned'),
                       rejected_searches=sum(1-q['selected'] for q in ledger),limit_basis='per search')
    aa,ss=recover(p,key,setting['strategy']) if success else ([],[])
    result=dict(summary=summary,anchors=aa,samples=ss,paths=paths)
    if integrated:result['ledger']=ledger
    (sub/'verified.json').write_text(json.dumps(result),encoding='utf8')
    print(summary,flush=True)
    return result
def combine():
    rows=[read(p) for p in sorted(index.glob('*/verified.json'))]
    for k,file in [('summary','S13_campaigns'),('paths','S14_applied_paths'),('anchors','S15_new_markers'),('samples','S16_new_clocks')]:
        points=[r for x in rows for r in ([x[k]] if k=='summary' else x[k])]
        if points:save(out/(file+'.csv'),points)
    z={x['summary']['case']:x for x in rows}
    if {'split-B1-P-3-360-16','split-B1-L-3-1080-16'}<=z.keys():
        a,b=z['split-B1-P-3-360-16'],z['split-B1-L-3-1080-16']
        for x,y in zip(a['paths'],b['paths'],strict=True):
            assert all(x[k]==y[k] for k in ['index','step','duration_s','scene','frames_sha256','campaign_s','preflight_sha256'])
        assert all(x['compressed_sha256']!=y['compressed_sha256'] for x,y in zip(a['paths'],b['paths']))
        print('All ordered motion frames match',len(a['paths']))
if __name__=='__main__':
    for k in sys.argv[1:]:inspect(k)
    combine()
