"""Build portable, per-candidate records. No simulator dependencies; run after projections."""
from anchors import table,save,read,sha,close
import json,sys,itertools,statistics,collections,math
from pathlib import Path
S=Path(__file__).resolve().parents[1]
T=S/'raw/roots';out=S.parent/'paper/supplement'
partial='--partial' in sys.argv
def digest(p):return sha(json.dumps(p,sort_keys=True,separators=(',',':'),allow_nan=False).encode())
def cohort(loc):return 'baseline' if loc in ('grid','services','split') else 'offset' if loc.startswith('shift') else 'permutation'
def batch_count(gate,m,n):
    if not n:return 0
    if gate=='L':return 1
    if gate=='E':return n
    first=m+(gate=='P')
    return 1+int(0<first<n)
def total(rows,key):return sum(r[key] for r in rows)
def root(a,cs,vs,paths):
    key=a['key'];tag=key.split('-')[0]
    assert a['complete'] and not a['execution']
    assert a['limit'][0]>=a['G'] and a['limit'][1]>=a['C']
    # The two counters are inherited by the next child; no fitted censoring rule.
    c,g,i=0,0,0
    trial=[];prefix=[]
    for j,x in enumerate(a['groups'],1):
        gen=x['generation'];audit=x['audits']
        u0=v0=0
        accepted=x.get('accepted',[])
        if x['success']:
            assert len(accepted)==len([t for t in accepted if t[1]])
            assert all(r['ok'] for r in audit[-len(accepted):])
            assert [(r['step'],r['trace']) for r in audit[-len(accepted):]]==[(r[0],r[1]) for r in accepted]
        records=x['candidates'][:]
        if x['success']:
            final=x['decision']
            assert final['preflights']==len(gen) and final['candidates']==len(records)+1
            records.append(dict(candidate=final['candidates'],preflights=len(gen),audit_at=len(audit),reason='selected',
                                layout=final['layout'],relocations=final['relocations']))
        else:
            attempts=x['details'].get('candidates',0)
            if len(records)<attempts:
                assert attempts==len(records)+1
                records.append(dict(candidate=attempts,preflights=len(gen),audit_at=len(audit),reason='interrupted'))
        for local,r in enumerate(records,1):
            assert local==r['candidate']
            u1=r['preflights'];v1=r['audit_at']
            motions=gen[u0:u1]; checks=audit[v0:v1]
            u,v=len(motions),len(checks)
            assert v<=u and all(x['step']==y['step'] for x,y in zip(motions,checks))
            assert all(x['ok'] for x in checks[:-1])
            c+=1;g+=u
            reason=r['reason'];gate=a['gate']
            if reason=='selected':
                decision='selected'
                assert u==v==len(accepted)
            elif reason=='interrupted':decision='interrupted'
            elif reason=='loaded_open_vial_route_screen':
                assert not u
                decision='distance'
            elif checks and not checks[-1]['ok']:
                decision='audit'
                assert checks[-1]['step']==r['step_id']
            else:decision='generation' if motions and 'frames' not in motions[-1] else 'projection'
            relocations=r.get('relocations')
            m=len(relocations) if relocations is not None else sum(z['kind']=='relocate_module' for z in motions)
            coords=r.get('layout')
            d=dict(key=key,child=j,group=x['group'],members='+'.join(x['members']),local=local,C=c,
                   G_inc=u,G=g,A_inc=v,A=v1+i,batches=batch_count(gate,m,v),
                   poses=sum(z['n']+z['extra'] for z in checks),hits=sum(z['hit'] for z in checks),
                   outcome=decision,step=r.get('step_id',''),kind=r.get('kind',''),reason=reason,
                   moves=' '.join(f'{k}>{l}' for k,l in relocations) if relocations is not None else '',
                   layout_M01_to_M05=''.join(coords[q][1:] for q in sorted(coords)) if coords else '',
                   calls_sha256=digest([[z['step'],z.get('frames',None)] for z in motions]),
                   audits_sha256=digest([[z['step'],z['trace'],int(z['ok'])] for z in checks]))
            trial.append(d)
            for k,h in enumerate(checks,1):
                vs.append(dict(key=key,C=c,position=k,step=h['step'],preflight_sha256=h['trace'],
                               receipt_key=h['cache'],cache_hit=int(h['hit']),passed=int(h['ok']),
                               base_poses=h['n'],interpolated=h['extra'],first_pair='/'.join(h['bad'][0]['pair']) if h['bad'] else '',
                               first_pair_gap_mm=h['bad'][0]['gap_mm'] if h['bad'] else ''))
            for z in accepted if decision=='selected' else ():
                prefix.append(z)
                paths.append(dict(key=key,child=j,C=c,index=len(prefix),step=z[0],preflight_sha256=z[1],duration_s=z[2]))
            u0,v0=u1,v1
        assert len(gen)==u0 and len(audit)==v0
        i+=v0
    cs.extend(trial)
    assert a['G']==g and a['C']==c and i==total(trial,'A_inc'),key
    assert a.get('prefix_hash',digest([]))==digest(prefix)
    close(a.get('prefix_duration_s',0),sum(x[2] for x in prefix))
    if a['success']:assert a['work_done']==3
    if tag.startswith('warm'):assert all(t['hits']==t['A_inc'] for t in trial)
    return dict(key=key,series=tag,cohort=cohort(a['loc']),layout=a['loc'],strategy=a['strategy'],width=a['width'],gate=a['gate'],
                cap_G=a['limit'][0],cap_C=a['limit'][1],initial=a['initial'],G=g,C=c,A=i,batches=total(trial,'batches'),
                logical_poses=total(trial,'poses'),hits=total(trial,'hits'),completed_children=sum(h['success'] for h in a['groups']),
                vials=a.get('work_done',0),prefix_steps=len(prefix),prefix_duration_s=a.get('prefix_duration_s',0),
                planned=int(a['success']),within_360_16=int(a['success'] and g<=360 and c<=16),reason=a['reason'],
                elapsed_s=a['elapsed'],cold_initial=int(a['cold']),prefix_sha256=a.get('prefix_hash',''),scene_sha256=a['scene'],
                layout_sha256=a['layout_hash'],program_sha256=a['plan_hash'],overlay_sha256=a['overlay'])
def paired(rows,cs):
    group=collections.defaultdict(dict)
    for a in rows:
        if a['series'] in ('main','alt'):group[a['layout'],a['width']][a['gate']]=a
    by_key=collections.defaultdict(list)
    for c in cs:by_key[c['key']].append(c)
    for (l,w),data in sorted(group.items()):
        if 'L' not in data or 'P' not in data:continue
        a=data['L'];b=data['P']
        for gate,x in data.items():
            assert all(a[k]==x[k] for k in ('scene_sha256','layout_sha256','program_sha256','overlay_sha256','initial'))
            if a['planned']:
                assert x['planned'] and x['G']<=a['G'] and x['prefix_sha256']==a['prefix_sha256'] and x['C']==a['C'],(l,w,gate)
            if a['planned'] or not x['planned'] and x['C']==a['C']:
                assert len(by_key[a['key']])==len(by_key[x['key']])
            assert x['C']>=a['C'] or x['initial']!='passed',(l,w,gate,'lost candidate')
            for c,d in zip(by_key[a['key']],by_key[x['key']]):
                if 'interrupted' in (c['outcome'],d['outcome']):break
                assert all(c[k]==d[k] for k in ('child','C','moves','layout_M01_to_M05','members')),(l,w,gate,c,d)
                assert (c['outcome']=='selected')==(d['outcome']=='selected')
                assert d['G_inc']<=c['G_inc']
        both=a['planned'] and b['planned']
        yield dict(layout=l,cohort=a['cohort'],width=w,
                   outcome_360=('both' if a['within_360_16'] else ('P_only' if b['within_360_16'] else 'neither')),
                   outcome_1080=('both' if both else ('P_only' if b['planned'] else 'neither')),
                   L_G=a['G'],P_G=b['G'],L_C=a['C'],P_C=b['C'],L_A=a['A'],P_A=b['A'],
                   saved_calls_if_both=a['G']-b['G'] if both else '',
                   added_audits_if_both=b['A']-a['A'] if both else '',
                   same_selected_hash_if_both=int(a['prefix_sha256']==b['prefix_sha256']) if both else '',
                   E_G=data.get('E',{}).get('G',''),R_G=data.get('R',{}).get('G',''))
def transfer():
    rows=[];rec=[]
    for p in sorted((S/'raw/transfer').glob('*.json')):
        a=read(p)
        previous=1
        for i,g in enumerate(a['results'] or [{}],1):
            u=g.get('G',0);c=g.get('C',0);success=g.get('success',False)
            audits=g.get('audits',[])
            strict=int(success and u<=360 and c<=16)
            if success:assert digest(g['accepted'])==g['hash']
            rows.append(dict(layout=a['loc'],gate=a['gate'],initial=a['initial'],index=i,group=g.get('group',''),
                             G=u,C=c,A=len(audits),logical_poses=sum(k['n']+k['extra'] for k in audits),
                             reached_at_360=previous,within_360_16=strict,chain_at_360=previous*strict,
                             planned=int(success),reason=g.get('reason',a['initial']),steps=len(g.get('accepted',[])),
                             prefix_sha256=g.get('hash',''),before_sha256=g.get('state',''),layout_sha256=a['layout_hash'],
                             program_sha256=a['compiled_hash'],scene_sha256=a['scene'],overlay_sha256=a['overlay']))
            for f in g.get('rejects',[]):
                rec.append(dict(layout=a['loc'],gate=a['gate'],index=i,group=g['group'],C=f['candidate'],G=f['preflights'],
                    step=f.get('step_id',''),kind=f.get('kind',''),reason=f['reason']))
            previous*=strict
    for r in rows:
        for b in rows:
            if r['gate']=='L' and b['gate']=='P' and r['layout']==b['layout'] and r['index']==b['index']:
                assert all(r[k]==b[k] for k in ('initial','group','before_sha256','layout_sha256','program_sha256','scene_sha256'))
                if r['planned']: assert b['prefix_sha256']==r['prefix_sha256'] and b['G']<=r['G']
    if rows:save(out/'S23_transfer.csv',rows)
    if rec:save(out/'S24_transfer_rejections.csv',rec)
    if not partial:assert len({(r['layout'],r['gate']) for r in rows})==8
def main():
    rows=[];cs=[];vs=[];paths=[]
    for p in sorted(T.glob('*.json')):
        a=read(p)
        if a['key'].startswith(('warm','cold')):rows.append(root(a,[],[],[]))
        else:rows.append(root(a,cs,vs,paths))
    outcomes=list(paired(rows,cs))
    for n,tab in (('S18_searches',rows),('S19_candidates',cs),('S20_checks',vs),('S21_selected',paths),('S22_paired',outcomes)):
        if tab:save(out/(n+'.csv'),tab)
        print(n,len(tab))
    for w in (3,2,1):
        v=[r for r in outcomes if r['width']==w]
        print(w,len(v),collections.Counter(r['outcome_360'] for r in v),collections.Counter(r['outcome_1080'] for r in v))
    for a in rows:
        if a['layout']=='split' and not a['series'].startswith('warm'):
            print(a['key'],*(a[k] for k in ('G','C','A','batches','logical_poses','vials','prefix_steps','planned')))
    recovered=[r for f in sorted((S/'raw/recovery').glob('*/readback.csv')) for r in table(f)]
    if recovered:save(out/'S17_recovery.csv',recovered)
    if not partial:
        assert len(outcomes)==102 and sum(r['series']=='main' for r in rows)==204
        assert sum(r['series']=='alt' for r in rows)==68 and sum(r['series'].startswith('warm') for r in rows)==48
        assert len({r['case'] for r in recovered})==2
    transfer()
if __name__=='__main__':main()

