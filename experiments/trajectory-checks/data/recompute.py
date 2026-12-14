"""Independent numerical checks using only the supplied CSV files. Python >= 3.10.
Run without -O. No third-party packages, network or robot access. The simulator, CAD,
full raw trajectories and source receipts are not reproduced by these arithmetic checks.
"""
from pathlib import Path
from collections import Counter,defaultdict
from statistics import mean,median
import csv,hashlib,itertools,json,math,sys
import geometry
from budget import fits,read
if not __debug__:raise RuntimeError('Run without -O. The checks require assertions.')
D=Path(__file__).resolve().parent
def f(s):return float(s)
def n(s):return int(s)
def fields(r,keys):return tuple(r[k] for k in keys.split())
def group(rows,*keys):
    d=defaultdict(list)
    for r in rows:d[r[keys[0]] if len(keys)==1 else tuple(r[k] for k in keys)].append(r)
    return d
def idx(rows,*keys):
    d=group(rows,*keys)
    assert all(len(v)==1 for v in d.values()),keys
    return {k:v[0] for k,v in d.items()}
def span(v):return max(v)-min(v)
def identical(a,b,tol=1.e-6):
    assert math.isfinite(float(a)) and math.isfinite(float(b)) and abs(f(a)-f(b))<=tol,(a,b)
def sha(x):return hashlib.sha256(json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
def hash64(v):return len(v)==64 and all(z in '0123456789abcdef' for z in v)
def flag(x):
    assert x in ('0','1','True','False')
    return x in ('1','True')
def evidence():
    p=D/'SHA256SUMS.txt'
    if p.is_file():
        for line in p.read_text(encoding='utf8').splitlines():
            expected,name=line.split('  ',1)
            target=(D/name).resolve()
            assert target.is_relative_to(D) and target.is_file(),name
            assert hashlib.sha256(target.read_bytes()).hexdigest()==expected,name
        print('Supplied file digests agree.')
def markers(markers,samples,paths):
    assert len(markers)==2*len(samples)>0
    b=idx(markers,'case','sample','anchor');p=idx(paths,'case','seq')
    for s in samples:
        pair=[b[s['case'],s['sample'],k] for k in ['start','draw']]
        for a,k in zip(pair,('start_s','draw_s')):
            assert a['run_id']==s['run_id'] and a['vial']=='V-'+s['sample']
            y=p[a['case'],a['event']]
            assert a['step']==y['step'] and a['compressed_sha256']==y.get('compressed_sha256',y.get('sha256'))
            assert hash64(a['scene_sha256']) and a['volume_uL']==('500' if k=='start_s' else '100')
            identical(a['duration_s'],y['duration_s'])
            identical(f(a['mark_s'])-f(a['pre_mark_s']),f(a['volume_uL'])/f(a['rate_uL_s']))
            stamp=f(a['commit_s'])-f(a['duration_s'])+f(a['pre_mark_s' if k=='start_s' else 'mark_s'])
            identical(stamp,a['reconstructed_s']);identical(stamp,s[k])
            identical(a['native_s'],a['commit_s'] if s['policy']=='B0' else stamp)
        identical(s['age_s'],f(s['draw_s'])-f(s['start_s']))
        identical(s['delay_s'],f(s['age_s'])-1800)
        identical(s['native_delay_s'],f(pair[1]['native_s'])-f(pair[0]['native_s'])-1800)
        identical(s['correction_s'],f(s['delay_s'])-f(s['native_delay_s']))
    return group(samples,'case')
def archive():
    cases=idx(read(1),'case')
    paths=read(31)
    assert len(cases)==31 and len(paths)==9690 and all(flag(a['matched']) and hash64(a['sha256']) for a in paths)
    assert len(read(7))==504 and len(read(8))==252
    common=markers(read(7),read(8),paths)
    raw=group(read(2),'case');by=group(paths,'case')
    target=idx(read(6),'case','sample')
    print('\nArchive   matrix by first repetition, followed by four diagnostics')
    print('case                  paths    active     wait    total   mean delay   age range')
    for k,t in cases.items():
        assert len(by[k])==n(t['paths']) and all(a['run_id']==t['run_id'] for a in by[k])
        if t['status']!='completed':
            assert t['reason']=='budget_exhausted' and not by[k] and not common[k] and t['total']==''
            if k.endswith('r1'):print(k,'     stopped before motion')
            continue
        assert len(raw[k])==len(common[k])==9 and len({q['sample'] for q in raw[k]})==9
        for r in raw[k]:
            tar=target[k,r['sample']]
            identical(tar['age_s'],r['age_s'])
            identical(f(r['ready_s'])-f(r['start_s']),1800)
            identical(f(r['hard_s'])-f(r['ready_s']),3600)
            identical(f(r['draw_s'])-f(r['start_s']),r['age_s'])
            identical(f(r['draw_s'])-f(r['ready_s']),r['delay_s'])
        identical(sum(f(q['duration_s']) for q in by[k]),t['active'])
        identical(f(t['active'])+f(t['advance']),t['total'])
        identical(mean(f(q['delay_s']) for q in raw[k]),t['mean'])
        ages=[f(q['age_s']) for q in common[k]]
        if k.endswith('r1') or '-r' not in k:
            print(f"{k:21} {len(by[k]):4d}  {f(t['active']):8.2f} {f(t['advance']):8.2f} {f(t['total']):8.2f} {mean(ages)-1800:10.2f}  {span(ages):10.2f}")
    matrix=[k for k in cases if '-r' in k]
    assert len(matrix)==27 and sum(cases[k]['status']=='completed' for k in matrix)==24
    assert sum(len(by[k]) for k in matrix)==8472
    for k in matrix:
        template=cases[k[:-1]+'1']
        for q in ('status','paths','tips','active','advance','total','mean','maximum','age_range'):
            assert cases[k][q]==template[q],(k,q)
    for t in read(3):
        assert n(t['prior_paths'])==sum(n(a['seq'])<n(t['seq']) for a in by[t['case']])
    assert len(read(3))==12
    assert sum(t['policy']=='B0' for t in read(7))==162
    print('B0 correction (s)',round(mean(f(t['correction_s']) for t in read(8) if t['policy']=='B0'),6))
    same=read(5)
    assert len(same)==304
    for x,b,z in zip(same,by['grid-B2-r1'],by['demonstration'],strict=True):
        assert all(flag(x[k]) for k in ('same_step','same_duration','same_scene','same_frames'))
        assert not flag(x['same_file']) and b['sha256']!=z['sha256']
        assert x['base_frames']==x['early_frames'] and hash64(x['base_frames'])
        assert b['seq']==x['base_seq'] and z['seq']==x['early_seq'] and b['step']==x['step']==z['step']
        identical(b['duration_s'],z['duration_s'])
    sample=idx(read(8),'case','sample')
    for t in read(4):
        a,b=[sample[t[k],t['sample']] for k in ('base','comparison')]
        for q in ('start','draw','delay'):identical(f(b[q+'_s'])-f(a[q+'_s']),t['delta_'+q])
    def ages(k):return {q['sample']:f(q['age_s']) for q in common[k]}
    x,y=ages('grid-B2-r1'),ages('demonstration')
    for k in x:
        identical(sample['grid-B2-r1',k]['start_s'],sample['demonstration',k]['start_s'])
        identical(x[k]-y[k],82.387745)
    def contrasts(a):return {(i,j):a[i]-a[j] for i,j in itertools.combinations(sorted(a),2)}
    p,q=contrasts(x),contrasts(y)
    assert len(p)==36
    for k in p:identical(p[k],q[k])
    u,v=contrasts(ages('batch-3')),contrasts(ages('batch-5'))
    w=max(u,key=lambda k:abs(u[k]-v[k]))
    assert w==('S04','S05') and u[w]<0<v[w]
    print('Matched paths and unchanged pairwise differences',len(same),len(p))
    print('4 + 5 minus 3 + 3 + 3 (s)',*[round(f(cases['batch-5'][i])-f(cases['batch-3'][i]),3) for i in ['active','advance','total','mean']])
    print('Largest age contrast change',w,round(u[w],3),round(v[w],3))
    return cases
def commit_checks():
    a=read(9);b=read(10);v=read(28);z=read(17)
    assert len(a)==2664 and len({t['root'] for t in a})==7
    for t in a:assert flag(t['actual_allow'])==flag(t['expected_allow'])==(t['case']!='same_root')
    x=sum(r['child_allow']!=r['expected_allow'] for r in a)
    y=sum(r['global_allow']!=r['expected_allow'] for r in a)
    assert (x,y)==(1222,294)
    print('\nMembership tests, child errors, global errors',len(a),x,y)
    for q in (b,v):
        assert all(t['observed']==t['expected'] and t['unchanged_assignments']==t['replay_exact']=='1' for t in q)
    assert len(b)==14 and len(v)==18
    for q,m in [(b,2),(v,0)]:
        assert sum(t['label']=='finished_sibling' and t['observed']=='allow' for t in q)==m
    assert sum(t['observed']=='stale_rejected' for t in v)==4
    actions=group(z,'case','event')
    for k,items in actions.items():
        kinds={q['condition'] for q in items}
        assert kinds=={'valid','missing','tx_mismatch'}|({'bad_digest'} if flag(items[0]['motion']) else set())
        assert len(kinds)==len(items)
        for t in items:
            assert t['second_call_no_change']==t['ledger_check']==t['event_replay']=='1'
            ok=t['condition']=='valid'
            assert ok==flag(t['commits'])==flag(t['first_return'])
            assert t['outcome']==('one_commit' if ok else 'stop_unknown')
            if ok:assert t['checked_state_sha256']==t['expected_after_sha256']
    assert len(actions)==717 and len(z)==2832
    print('Intent recoveries',dict(Counter(t['outcome'] for t in z)))
def searches(complete):
    s=idx(read(18),'key');c=group(read(19),'key');a=group(read(20),'key','C');p=group(read(21),'key')
    if complete:
        assert len(s)==326
        assert Counter(t['series'] for t in s.values())['main']==204
        assert Counter(t['series'] for t in s.values())['alt']==68
        assert len(read(22))==102
    for key,r in s.items():
        if r['series'].startswith('warm'):
            assert r['hits']==r['A']
            o=('main' if r['gate'] in 'LP' else 'alt')+key[key.index('-'):]
            assert all(r[k]==s[o][k] for k in ('prefix_sha256','G','C','A','batches','logical_poses','program_sha256','scene_sha256'))
            continue
        if r['initial']!='passed':
            assert n(r['G'])==n(r['C'])==len(c[key])==0 and not flag(r['planned'])
            continue
        g=i=h=m=b=0;selected=[]
        for j,t in enumerate(c[key],1):
            assert n(t['C'])==j
            q=a[key,t['C']];g+=n(t['G_inc']);i+=len(q)
            h+=sum(flag(l['cache_hit']) for l in q)
            poses=sum(n(l['base_poses'])+n(l['interpolated']) for l in q)
            assert poses==n(t['poses']) and len(q)==n(t['A_inc'])
            assert n(t['G'])==g and n(t['A'])==i
            assert len(q)<=n(t['G_inc'])
            assert sha([[x['step'],x['preflight_sha256'],n(x['passed'])] for x in q])==t['audits_sha256']
            assert all(flag(x['passed']) for x in q[:-1])
            if t['outcome']=='audit':assert not flag(q[-1]['passed'])
            if t['outcome']=='selected':
                assert all(flag(x['passed']) for x in q) and len(q)==n(t['G_inc'])
                selected.extend((x['step'],x['preflight_sha256']) for x in q)
            if t['outcome']=='distance':assert n(t['G_inc'])==0
            m+=poses;b+=n(t['batches'])
        assert (g,len(c[key]),i,m,h,b)==tuple(n(r[k]) for k in ('G','C','A','logical_poses','hits','batches')),key
        assert len(selected)==n(r['prefix_steps'])==len(p[key])
        assert selected==[(z['step'],z['preflight_sha256']) for z in p[key]]
        identical(sum(f(x['duration_s']) for x in p[key]),r['prefix_duration_s'])
        assert sha([[x['step'],x['preflight_sha256'],f(x['duration_s'])] for x in p[key]])==r['prefix_sha256'],key
        assert flag(r['planned'])==(n(r['vials'])==3)
        assert fits(r)==flag(r['within_360_16'])
    print('\nSearch outcomes with original limits')
    for w in ['3','2','1']:
        subset=[t for t in read(22) if t['width']==w]
        if complete:assert len(subset)==34
        if not subset:continue
        print('Width',w,dict(Counter(t['outcome_360'] for t in subset)),'deep',dict(Counter(t['outcome_1080'] for t in subset)))
        for t in subset:
            base=f"main-{t['layout']}-B1-{w}-"
            x,y=s[base+'L'],s[base+'P']
            assert all(x[k]==y[k] for k in ('initial','scene_sha256','program_sha256','layout_sha256'))
            for v,k in [(360,'outcome_360'),(1080,'outcome_1080')]:
                outcome=('both' if fits(x,v) and fits(y,v) else 'P_only' if fits(y,v) else 'L_only' if fits(x,v) else 'neither')
                assert outcome==t[k] and outcome!='L_only'
            if flag(x['planned']):
                assert x['prefix_sha256']==y['prefix_sha256'] and n(y['G'])<=n(x['G']) and x['C']==y['C']
                assert n(t['saved_calls_if_both'])==n(x['G'])-n(y['G'])
                for aa,bb in zip(c[x['key']],c[y['key']],strict=True):
                    assert fields(aa,'moves layout_M01_to_M05 group members')==fields(bb,'moves layout_M01_to_M05 group members')
                    assert n(aa['G_inc'])>=n(bb['G_inc'])
            else:assert not t['saved_calls_if_both']
    matched_traces(s,c,a,complete)
    gates=[s[('main' if g in 'LP' else 'alt')+'-split-B1-3-'+g] for g in 'LRPE']
    assert [n(h['G']) for h in gates]==[813,309,105,91]
    assert [n(h['A']) for h in gates]==[88,90,91,91]
    assert [n(h['batches']) for h in gates]==[12,17,14,91] and len({h['prefix_sha256'] for h in gates})==1
    print('Split 3, L / R / P / E',[(r['G'],r['C'],r['A'],r['batches']) for r in gates])
    led=read(30)
    for st,grp in group(led,'strategy').items():
        gg=cc=0
        for q in grp:
            assert flag(q['exact_agreement'])
            gg+=n(q['G']);cc+=n(q['C'])
            assert n(q['cumulative_G'])==gg and n(q['cumulative_C'])==cc
        assert (gg,cc)==((360,7) if st=='B1' else (1059,34))
    b=[s[k] for k in ['fixed-split-B2-3-L','strict-split-B2-3-P','strict-split-B2-3-E']]
    assert len({t['prefix_sha256'] for t in b})==1 and [n(t['G']) for t in b]==[587,87,73]
    return s

def resources(complete):
    runs=read(25);gates=group(runs,'gate')
    if complete:assert len(runs)==16 and len(gates)==4
    for q in runs:
        assert n(q['workers'])==3 and n(q['initial_cache'])==0 and n(q['complete'])==1
        assert n(q['offered'])==n(q['offered_hits'])+n(q['submitted'])
        assert n(q['submitted'])==n(q['cancelled'])+n(q['computed'])
        assert n(q['computed'])==n(q['speculative'])+n(q['distinct_consumed'])
        assert n(q['logical_checks'])==n(q['logical_hits'])+n(q['distinct_consumed'])
        assert n(q['poses_computed'])>=n(q['poses_consumed_unique'])
        identical(f(q['planning_s'])+f(q['shutdown_s']),q['total_s'])
    if complete:
        for i,order in enumerate(('LPER','PRLE','REPL','ELRP'),1):
            assert ''.join(x['gate'] for x in runs if n(x['block'])==i)==order
    print('\nResource measurements, cold receipt cache per solve')
    for gate in 'LRPE':
        a=gates[gate]
        if not a:continue
        b=[f(x['planning_s']) for x in a];q=[n(x['computed']) for x in a];z=[n(x['speculative']) for x in a]
        print(gate,len(b),'planning median, min, max (s)',*[round(y,2) for y in (median(b),min(b),max(b))],
             'computed',min(q),max(q),'excess',min(z),max(z))
    hot=[r for r in read(18) if r['series'].startswith('warm')]
    if complete:assert len(hot)==48
    for loc,m in group(hot,'layout').items():
        print(loc,'warm elapsed medians (s)',{g:round(median(f(z['elapsed_s']) for z in h),2) for g,h in group(m,'gate').items()})
def motion_match(a,b):
    return all(x[k]==y[k] for x,y in zip(a,b,strict=True) for k in ('step','duration_s','scene','frames_sha256','preflight_sha256'))
def campaigns(start,complete,searches):
    runs=idx(read(start),'case');p=read(start+1);by=group(p,'case')
    sampled=markers(read(start+2),read(start+3),p)
    if complete:assert len(runs)=={13:8,33:12,82:4,92:2}[start]
    print('\nSimulated applications and clocks')
    for key,r in runs.items():
        a=by[key]
        assert r['replay_exact']==r['liquid_conserved']=='1' and r['pending']=='0'
        assert len(a)==n(r['paths']) and sum(n(t['cache']) for t in a)==n(r['cache_hits'])
        assert n(r['protocol_done'])+n(r['relocations'])==n(r['archive_actions'])+len(a)
        assert all(n(t['index'])==i and t['run_id']==r['run_id'] for i,t in enumerate(a,1))
        assert all(hash64(t[k]) for t in a for k in ['scene','compressed_sha256','frames_sha256','preflight_sha256'])
        identical(sum(f(t['duration_s']) for t in a),r['prefix_active_s'])
        if r['status']=='completed':
            identical(f(r['prefix_active_s'])+f(r['prefix_wait_s']),r['total_s'])
            assert len(sampled[key])==9 and n(r['archives'])==18
        else:assert not sampled[key] and not r['total_s'] and r['reason']
        if start in (13,82,92):
            assert n(r['work_G'])<=n(r['limit_G']) and n(r['work_C'])<=n(r['limit_C'])
            tag=f"main-{r.get('layout','split')}-B1-{r['work_width']}-{r['gate']}" if r['policy']=='B1' else 'fixed-split-B2-3-L'
            work=[h for h in a if h['step'].startswith('WORK-01')]
            assert len(work)==n(r['working_paths'])
            if tag in searches:
                projected=searches[tag]
                if flag(r['work_complete']):
                    assert r['work_G']==projected['G'] and r['work_C']==projected['C']
                    signature=[[h['step'],h['preflight_sha256'],f(h['duration_s'])] for h in work]
                    assert sha(signature)==projected['prefix_sha256'],key
                else:assert not fits(projected,n(r['limit_G']),n(r['limit_C']))
        summary=[f(s['delay_s']) for s in sampled[key]]
        print(key.rjust(23),r.get('G_total',r['work_G']),r['status'],r['replacements'],len(a),
              round(f(r['total_s']),2) if r['total_s'] else 'NA',round(mean(summary),2) if summary else 'NA')
    if start==13:
        a=by['split-B1-P-3-360-16'];b=by['split-B1-L-3-1080-16']
        assert len(a)==len(b)==377 and motion_match(a,b)
        assert all(t['campaign_s']==q['campaign_s'] and t['compressed_sha256']!=q['compressed_sha256'] for t,q in zip(a,b))
        print('Identical ordered motion and commit clocks',len(a))
        return
    if start in (82,92):return
    ledger=group(read(37),'case')
    for key,r in runs.items():
        q=ledger[key]
        assert len(q)==n(r['attempts']) and sum(n(t['selected'])==0 for t in q)==n(r['rejected_searches'])
        assert all(n(t['G'])<=360 and n(t['C'])<=16 for t in q)
        for k in ('G','C'):
            assert sum(n(t[k]) for t in q)==n(r[k+'_total'])
            assert sum(n(t[k]) for t in q if t['batch_root']=='WORK-01')==n(r['work_'+k])
    if not complete and not (D/'S38_motion_prefix.csv').exists():return
    ref=read(39);entries=read(38)
    if complete:assert len(ref)==915 and len(entries)==21
    all_paths={**by,**group(ref,'case')}
    for r in entries:
        a,b=all_paths[r['reference']],all_paths[r['comparison']]
        size=times=0
        for x,y in zip(a,b):
            if not motion_match([x],[y]):break
            size+=1;times+=abs(f(x['campaign_s'])-f(y['campaign_s']))<1.e-6
        assert size==n(r['equal_prefix']) and times==n(r['equal_clocks_in_prefix'])
        if r['reference'].endswith('r1'):assert size==times==len(a)==len(b)
def projections(complete):
    cp=read(26);rejects=group(read(27),'key')
    if complete:assert len(cp)==84
    counts=Counter()
    for r in cp:
        q=rejects[r['key']]
        assert n(r['screens'])==sum(x['reason']=='loaded_open_vial_route_screen' for x in q)
        if r['D']=='0':assert not n(r['screens'])
        if r['planned']=='1':assert n(r['C'])==1+len(q)
        if r['gate']=='L' and r['D']=='0':assert r['original_agreement']=='1'
        assert flag(r['within_360_16'])==(n(r['G'])<=360 and n(r['C'])<=16 and flag(r['planned']))
        if flag(r['within_360_16']):counts[r['gate']+r['D']]+=1
    if complete:assert counts==Counter(L0=19,P0=21,L1=20,P1=21)
    print('\nB2 checkpoints within original bounds',dict(counts))
    for k,items in group(cp,'layout','group').items():
        if complete:assert len(items)==4
        assert len({r['before'] for r in items})==1
        if len({r['G'] for r in items})>1:
            print(k,{r['gate']+r['D']:n(r['G']) for r in items})
        assert len({r['prefix_sha256'] for r in items if r['planned']=='1'})==1,k
    ports=read(23);q=group(ports,'layout','index')
    if complete:assert len({(b['layout'],b['gate']) for b in ports})==8
    for t in ports:
        assert n(t['chain_at_360'])==n(t['reached_at_360'])*n(t['within_360_16'])
    for k,rows in q.items():
        print('Secondary protocol',k,{r['gate']:(r['G'],r['C'],r['planned']) for r in rows})
        assert len({r['before_sha256'] for r in rows})==1
        assert len({r['prefix_sha256'] for r in rows if flag(r['planned'])})<=1

def definitions(complete):
    rows=read(59);g=group(rows,'case')
    sources=read(1)+read(13)+read(33)
    if (D/'S54_positive_campaign.csv').exists():sources+=read(54)
    all_cases=idx(sources,'case')
    if complete:assert len(g)==len(all_cases)==52 and set(all_cases)==set(g)
    assert len({t['targets_sha256'] for t in rows})==1
    assert len({t['run_id'] for t in rows})==len(g)
    for k,program in g.items():
        r=all_cases[k]
        members=defaultdict(list)
        assert sum(n(t['committed_tips']) for t in program)==n(r['tips'])
        assert len({t['compiled_sha256'] for t in program})==1
        tips=[]
        for i,t in enumerate(program,1):
            assert t['run_id']==r['run_id'] and t['status']==r['status'] and n(t['ordinal'])==i
            assert t['rule']==r['policy']
            assert n(t['steps'])==sum(n(t[q]) for q in ('opens','closes','tip_count','archive_count','ejections','aspirations','dispenses','mixes','other'))
            assert n(t['other'])==0 and n(t['completed_steps'])<=n(t['steps'])
            if r['status']=='completed':assert t['completed_steps']==t['steps']
            assert n(t['width'])==len(t['members'].split())
            members[t['phase']]+=t['members'].split()
            for key in ('group_sha256','steps_sha256','targets_sha256','compiled_sha256'):assert hash64(t[key])
            tips+=t['tip_ids'].split()
        assert len({*tips})==len(tips)
        assert members['working_liquids']==['W32','W64','W80']
        # In B0 the characterization sample_id is the parent. Its group id names the receiver.
        if r['policy']=='B0':
            assert [t['group'] for t in program if t['phase']=='characterization']==[f'C{j:02d}' for j in range(1,10)]
        for phase,ch in [('synthesis','S'),('characterization','S' if r['policy']=='B0' else 'C')]:
            assert sorted(members[phase])==[ch+str(j).zfill(2) for j in range(1,10)]
        active=sum(n(t['completed_steps']) for t in program)
        if 'protocol_done' in r:assert active==n(r['protocol_done'])
        if 'steps' in r and r['status']=='completed':assert active==n(r['steps'])
        if r['status']=='completed':assert sum(n(t['committed_archives']) for t in program)==18
    def widths(k,phase):
        return [n(q['width']) for q in g[k] if q['phase']==phase]
    for k,expected in [('reaction',[2,1,2,1,2,1]),('demonstration',[3,3,2,1])]:
        assert widths(k,'characterization')==expected
        assert all(q['timing_flag']=='1' for q in g[k])
    for k,expect in [('batch-3',[3,3,3]),('batch-5',[4,5])]:
        assert widths(k,'synthesis')==expect
    assert widths('split-B2-r1','working_liquids')==[1,1,1]
    assert widths('split-B2-r1','synthesis')==[3,3,3]
    w=g['split-B1-P-3-360-16'][0]
    assert [n(w[t]) for t in ('steps','opens','closes','tip_count','ejections','aspirations','dispenses','mixes')]==[63,5,5,14,14,11,11,3]
    print('Final program definitions',len(g),'groups',len(rows),' common target digest',w['targets_sha256'][:14])
def extra_condition():
    import support
    z=support.main()
    technical=read(58)
    assert len(technical)==1
    fault=technical[0]
    assert all(fault[k]=='0' for k in ['intents','applied','completed','pending','used_for_outcomes'])
    assert fault['observed_trace']==z['1','1']['trace'] and fault['corrected_source_sha256']==z['1','1']['additional_source']
    identical(fault['bound_mm'],z['1','1']['minimum_bound_mm'])
    row=read(54)
    assert len(row)==1 and row[0]['run_id']!=fault['run_id']
    r=row[0];paths=read(55) if n(r['paths']) else []
    same='split-B1-Pgap-3-360-16'
    assert r['case']==same and r['gate']=='P' and n(r['limit_G'])==360 and n(r['limit_C'])==16
    assert n(r['work_G'])<=360 and n(r['work_C'])<=16
    assert r['replay_exact']==r['liquid_conserved']=='1' and r['pending']=='0'
    assert len(paths)==n(r['paths']) and all(t['case']==same and t['run_id']==r['run_id'] for t in paths)
    assert sum(n(h['cache']) for h in paths)==n(r['cache_hits'])
    assert all(hash64(t[k]) for t in paths for k in ['scene','compressed_sha256','preflight_sha256','frames_sha256'])
    identical(sum(f(t['duration_s']) for t in paths),r['prefix_active_s'])
    clear=sorted([t for t in z.values() if t['density_factor']=='1'],key=lambda t:n(t['test']))
    assert all(t['at_least_0p1']=='0' for t in clear[:-1])
    menu={t['candidate']:t for t in read(41) if t['gate']=='P'}
    if flag(r['work_complete']):
        first=clear[-1];choice=first['candidate']
        assert first['at_least_0p1']=='1' and choice==r['work_C']
        work=[v for v in paths if v['step'].startswith('WORK-01')]
        assert [v['preflight_sha256'] for v in work if v['step']=='WORK-01-01-open_vial']==[first['trace']]
        assert sha([[v['step'],v['preflight_sha256'],f(v['duration_s'])] for v in work])==menu[choice]['accepted_sha256']
        # On the rejected openings the extra condition stops just after the moves plus one skill.
        skipped={t['candidate'] for t in clear[:-1]}
        num=sum(len(menu[str(i)]['moves'].split())+1 if str(i) in skipped else n(menu[str(i)]['G']) for i in range(1,n(choice)+1))
        assert num==n(r['work_G'])
    if r['status']=='completed':
        identical(f(r['prefix_active_s'])+f(r['prefix_wait_s']),r['total_s'])
        assert len(markers(read(56),read(57),paths)[same])==9
    else:assert not r['total_s'] and r['reason']
    print('Added single-pair condition',r['status'],'work G / C',r['work_G'],r['work_C'],'paths',len(paths),'total',r['total_s'])
def ordering():
    import order_count,cadence_replay
    order_count.main()
    cap=read(43)
    for q in cap:
        if q['G_limit']=='360':
            print('Order counts: N, gate, eligible, fraction reaching, exposure ceiling',q['N'],q['gate'],q['eligible'],q['fraction'],q['exposure_ceiling'])
    controls=read(42)
    assert len(controls)==8
    by_order=group(controls,'order')
    base={n(r['candidate']):r for r in read(41) if r['gate']=='L'}
    ids=list(range(1,45))
    for name,permutation in [('release',ids),('reverse',ids[::-1]),('lexical',sorted(ids,key=lambda i:base[i]['layout_M01_to_M05'])),('travel',sorted(ids,key=lambda i:f(base[i]['travel_mm'])))]:
        assert len(by_order[name])==2
        for r in by_order[name]:assert list(map(int,r['ranked_ids'].split()))==permutation
    cadence_replay.main()
    import position_fit,slot_check
    position_fit.main()
    slot_check.main()
def cross_density():
    # S69 contains one fresh verdict for each distinct scene / full readback combination.
    expected=['grid-B2-L0','grid-B2-P0','split-B2-L0','split-B2-P0','split-B1-Pgap-3-360-16']
    source=[r for r in read(34)+read(55) if r['case'] in expected]
    paths=idx(source,'case','index')
    lengths={r['case']:int(r['paths']) for r in read(33)+read(54) if r['case'] in expected}
    assert [len([r for r in source if r['case']==x]) for x in expected]==[lengths[x] for x in expected]
    tests=idx(read(69),'evaluation_key')
    links=idx(read(70),'case','index')
    assert set(links)==set(paths)
    assert set(tests)=={x['evaluation_key'] for x in links.values()}
    scores=defaultdict(Counter)
    for k,v in links.items():
        r=paths[k]
        assert all(r[fld]==v[fld] for fld in ('case','index','run_id','step','seq','scene','frames_sha256'))
        token=sha([r['scene'],r['frames_sha256']])
        assert token==v['evaluation_key']
        x=tests[token]
        assert r['scene']==x['scene'] and r['frames_sha256']==x['frames_sha256'] and r['frames']==x['base_samples']
        scores[r['case']][x['status']]+=1
    assert {x['evaluator_sha256'] for x in tests.values()}=={t['evaluator'] for t in read(40)}
    for x in tests.values():
        assert hash64(x['verdict_sha256'])
        assert n(x['nominal_extra'])<=n(x['dense_extra']) and n(x['verified_fk'])<=n(x['base_samples'])
        assert (f(x['joint_deg']),f(x['jaw_mm']),f(x['object_mm']))==(.1875,.0625,.25)
        if x['status']=='passed':
            assert n(x['illegal_pairs'])==n(x['unresolved_pairs'])==0 and x['issue_counts']=='{}'
    print('Additional dense verification: applications / exact inputs / outcomes',len(links),len(tests),dict(Counter(r['status'] for r in tests.values())))
    print('Per request',dict(scores))
    print('Unique samples',[(k,sum(n(t[k]) for t in tests.values())) for k in ('base_samples','nominal_extra','dense_extra','verified_fk')])

def matched_traces(s,c,a,complete):
    total=0
    for row in read(22):
        loc=row['layout'];w=row['width'];gates=['L','P']
        if w=='3' and (complete or (row['E_G'] and row['R_G'])):gates+=['R','E']
        keys={g:('main' if g in 'LP' else 'alt')+'-'+loc+'-B1-'+w+'-'+g for g in gates}
        for g,k in keys.items():
            assert row[g+'_G']==s[k]['G']
            if g in 'LP':
                for col in ('C','A'):assert row[g+'_'+col]==s[k][col]
        if w=='3' and len(keys)==4:
            for fld in ('scene_sha256','program_sha256','layout_sha256','prefix_sha256','prefix_steps','prefix_duration_s','C','initial','planned'):
                assert len({s[k][fld] for k in keys.values()})==1,(loc,fld)
            assert s[keys['L']]['planned']=='1'
        for r,h in itertools.combinations(gates,2):
            x,y=keys[r],keys[h]
            for i,j in zip(c[x],c[y]):
                if 'interrupted' in (i['outcome'],j['outcome']):continue
                assert fields(i,'C local group moves layout_M01_to_M05')==fields(j,'C local group moves layout_M01_to_M05'),(x,y,i['C'])
                if i['G_inc']==j['G_inc']:assert i['calls_sha256']==j['calls_sha256']
                for u,v in zip(a[x,i['C']],a[y,j['C']]):
                    cols='position step preflight_sha256 passed base_poses interpolated'
                    assert fields(u,cols)==fields(v,cols),(x,y,i['C'],u['position'])
                    total+=1
    print('Pairwise matching consumed audit prefixes (checks, reuse counted)',total)

def repeated_costs():
    src=idx(read(25),'block','position','gate')
    dst=idx(read(73),'block','position','gate')
    assert len(src)==16 and set(src)==set(dst)
    cols='workers G C logical_checks offered distinct_consumed poses_consumed_unique prefix_sha256 rejections complete'
    for k,q in dst.items():
        a=src[k]
        assert fields(q,cols)==fields(a,cols),k
        assert n(q['initial_cache'])==n(q['distinct_consumed'])>0
        assert n(q['offered'])==n(q['offered_hits'])+n(q['submitted'])
        assert n(q['submitted'])==n(q['cancelled'])+n(q['computed'])
        assert n(q['computed'])==n(q['speculative'])
        assert n(q['logical_checks'])==n(q['logical_hits'])<=n(q['offered_hits'])
        assert (n(q['poses_computed'])>0)==(n(q['computed'])>0)
        assert hash64(q['receipt_inventory_sha256'])
        assert f(q['planning_s'])>0 and f(q['shutdown_s'])>=0
        identical(f(q['planning_s'])+f(q['shutdown_s']),q['total_s'])
    for g,h in group(list(dst.values()),'gate').items():
        assert len(h)==4
        b=[f(x['planning_s']) for x in h]
        u=[n(x['speculative']) for x in h]
        print('Repeated fully seeded three-worker',g,'median, min, max (s)',*[round(x,2) for x in (median(b),min(b),max(b))],'speculative',min(u),max(u))

def same_work():
    runs=read(74)
    assert len(runs)==8
    seq=[q for q in read(20) if q['key']=='alt-split-B1-3-E']
    assert len(seq)==91
    evidence=[[q['preflight_sha256'],n(q['passed']),n(q['base_poses']),n(q['interpolated'])] for q in seq]
    assert sum(z[2]+z[3] for z in evidence)==373358
    unique={q[0]:q[2]+q[3] for q in evidence}
    assert len(unique)==77
    ref=idx(read(18),'key')['alt-split-B1-3-E']
    result=[];seconds=[]
    for i,order in enumerate(('ES','SE','SE','ES'),1):
        a=[r for r in runs if n(r['block'])==i]
        assert ''.join(r['gate'] for r in a)==order
        assert [n(r['position']) for r in a]==[1,2]
        for r in a:
            assert [n(r[x]) for x in ('workers','initial_cache','C','rejections','G','logical_checks','offered','complete')]==[3,0,13,12,91,91,91,1]
            assert n(r['distinct_consumed'])==len(unique) and n(r['logical_hits'])==len(seq)-len(unique)
            assert n(r['poses_consumed_unique'])==sum(unique.values())
            assert n(r['offered'])==n(r['submitted'])+n(r['offered_hits'])
            assert n(r['submitted'])==n(r['computed'])+n(r['cancelled'])
            assert n(r['computed'])==n(r['distinct_consumed'])+n(r['speculative'])
            assert n(r['poses_computed'])>=n(r['poses_consumed_unique'])
            assert r['ordered_verdicts_sha256']==sha(evidence) and r['prefix_sha256']==ref['prefix_sha256']
            times=list(map(f,r['block_times_s'].split()));sizes=list(map(n,r['block_sizes'].split()))
            assert len(times)==len(sizes)==n(r['blocks']) and min(times)>=0
            assert sizes==([1]*91 if r['gate']=='E' else [1]*28+[63])
            identical(sum(times),r['check_region_s'])
            identical(sum(times)+f(r['other_s']),r['planning_s'])
            identical(f(r['planning_s'])+f(r['shutdown_s']),r['total_s'])
        e,s=sorted(a,key=lambda x:x['gate'])
        result.append(f(e['planning_s'])-f(s['planning_s']))
        seconds.append(f(e['check_region_s'])-f(s['check_region_s']))
    print('Same work, E minus S (s) by pair',result,'median',median(result),'check regions',seconds,'median',median(seconds))

def end_checks():
    repeated_costs()
    same_work()
    import handoff_check
    handoff_check.reconcile()
    import opening_check
    opening_check.main()
    import longer_check
    longer_check.verify()
    import clock_effects, pauses, prefix_memory, partition_costs, choose_checks
    pairs,detail,observed=partition_costs.calculate()
    print('Partition accounting',len(pairs),'contrasts. Compiled operations',observed)
    for key,results in sorted(detail.items()):print(key,results)
    control=choose_checks.load_shifted()
    assert len(control)==8 and set(control)==set(choose_checks.SHIFTED)
    assert choose_checks.evaluate(control['d2_xm30'],positions=[1,2,3])['extra_G']==124
    clock_effects.main()
    pauses.verify()
    import grid_wait
    elapsed=grid_wait.calculate()
    process=grid_wait.calculate(process=True)
    for r,s in zip(elapsed,process,strict=True):
        assert r['pair']==s['pair'] and r['cache']==s['cache']
        print('Last Grid group',r['pair'],r['cache'],'hypothetical full wait shifts (s)',
              [round(r[t],2) for t in ('S07','S08','S09','finish')],'CPU comparison',[round(s[t],2) for t in ('S07','S08','S09','finish')])
    prefix_memory.verify()
    ordering()
    extra_condition()
    cross_density()
    # The enlarged-budget B2 request provides an additional check on the accepted alternative.
    p=group(read(34),'case')
    b=group(read(14),'case')['split-B2-L-3-1080-48']
    for k,v in p.items():
        if k.startswith('split-B2-') and k[-2]=='P':
            ok=len(b)==len(v) and motion_match(b,v) and all(j['campaign_s']==i['campaign_s'] for i,j in zip(b,v))
            assert ok,k
            print('Cross-check against expanded Split B2',k,len(v),'all movements and commit clocks equal?',ok)

def main(complete=True):
    evidence()
    archive()
    commit_checks()
    geometry.main()
    search=searches(complete)
    resources(complete)
    campaigns(13,complete,search)
    projections(complete)
    if complete or (D/'S33_integrated.csv').exists():campaigns(33,complete,search)
    if complete or (D/'S59_groups.csv').exists():definitions(complete)
    if complete:
        campaigns(82,True,search)
        campaigns(92,True,search)
        import capacity_check
        capacity_check.verify()
        import gap_verify
        gap_verify.verify()
        import partition_confirm
        partition_confirm.verify()
        import interval_bounds
        interval_bounds.main()
        end_checks()
    print('\nAll supplied numerical checks passed.' if complete else '\nDevelopment pass on available rows only.')
if __name__=='__main__':main()


