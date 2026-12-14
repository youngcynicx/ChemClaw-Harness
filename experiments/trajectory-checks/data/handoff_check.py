"""Reconcile the three archived groups on the shared bench with the 12 new planning calls.
These tests read supplied tables only. Recomputing a kinematic witness needs the model.
"""
from collections import Counter,defaultdict
import hashlib,json,sys,re,math
from budget import read
if not __debug__:raise RuntimeError('Run with Python assertions enabled.')
def hash_json(x):
    return hashlib.sha256(json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
def valid(t):return re.fullmatch('[0-9a-f]{64}',t) is not None
def reconcile():
    searches,ref,calls=map(read,(75,76,77))
    assert len(searches)==12 and len(ref)==127 and len(calls)==508
    groups=defaultdict(list);stages=defaultdict(list)
    for r in ref:stages[int(r['stage'])].append(r)
    for r in calls:groups[int(r['stage']),r['rule']].append(r)
    assert set(groups)=={(i,h) for i in [1,2,3] for h in 'LPES'}
    assert len({r['scene_sha256'] for r in searches+ref})==1
    assert len({r['case'] for r in searches})==3
    for k in ('planner_sha256','original_sha256','overlay_sha256','layout_id','mujoco','numpy'):
        assert len({r[k] for r in searches})==1
    for a in searches:
        for k,v in a.items():
            if k.endswith('sha256'):assert valid(v),(k,v)
    summary=[];by_key={};seen=set()
    for stage,n in enumerate((46,58,23),1):
        anchor=stages[stage]
        a=[r for r in searches if int(r['stage'])==stage]
        assert len(anchor)==n and len(a)==4 and set(t['rule'] for t in a)==set('LPES')
        for s in ('protocol','world_revision','entry_seq','before_sha256','event_header_sha256','program_sha256','layout_sha256',
                  'reference_sha256','prefix_sha256','case'):
            assert len({t[s] for t in a})==1
        assert a[0]['world_revision']==str((0,317,900)[stage-1])
        mv=(1,6,2)[stage-1]
        assert [int(t['index']) for t in anchor]==list(range(1,n+1))
        assert all(int(x['event'])<int(y['event']) for x,y in zip(anchor,anchor[1:]))
        assert int(anchor[0]['event'])>int(a[0]['reference_event'])
        assert all(t['case']==a[0]['case'] for t in anchor)
        for t in anchor:
            for k in ('compressed_sha256','preflight_sha256','frames_sha256','scene_sha256'):assert valid(t[k])
            assert int(t['verified_fk'])==int(t['base_samples'])>0
            assert 0<=int(t['tip_tcp'])<=int(t['base_samples'])
        def fingerprint(z):
            return hash_json([[v['step'],v['preflight_sha256'],float(v['duration_s'])] for v in z])
        ref_hash=fingerprint(anchor)
        counts={}
        for s in a:
            h=s['rule'];key=(stage,h);by_key[key]=s
            assert s['group']=='WORK-01' and s['policy']==s['policy_used']==s['reference_policy']=='continuous'
            assert s['fallback']==s['reference_fallback']==s['rejected']=='0'
            assert s['matched']==s['placement_match']==s['accepted']==s['entry_match']==s['C']==s['reference_C']==s['attempts']=='1'
            assert s['cap_G']=='360' and s['cap_C']=='16' and s['reason']=='accepted'
            assert all(int(s[k])==n for k in ['reference_G','G','A','offered','selected'])
            assert int(s['reference_moves'])==int(s['moves'])==mv<=int(s['max_moves'])
            assert int(s['program_steps'])==n-mv
            assert s['prefix_sha256']==s['reference_sha256']==ref_hash
            sizes={'L':[n],'P':[mv+1,n-mv-1],'S':[1,1,1,n-3],'E':[1]*n}[h]
            assert list(map(int,s['block_sizes'].split()))==sizes and int(s['blocks'])==len(sizes)
            ids=[idx for idx,amount in enumerate(sizes,1) for _ in range(amount)]
            z=groups[key];counts[h]=len(sizes)
            assert len(z)==n and fingerprint(z)==ref_hash
            assert sum(int(q['cached']) for q in z)==int(s['cache_hits'])
            for t,r,b in zip(z,anchor,ids,strict=True):
                assert all(t[k]==r[k] for k in ('index','step','preflight_sha256','base_samples','extra_samples'))
                assert t['policy']=='continuous' and t['passed']=='1'
                assert float(t['duration_s'])>0 and t['duration_s']==r['duration_s']
                assert (t['kind']=='relocate_module')==(int(t['index'])<=mv)
                assert int(t['block'])==b and valid(t['cache_key'])
        summary.append((stage,mv,n,counts))
    for stage,order in zip((2,3,1),('LPES','ESPL','PLES')):
        for name in order:
            for c in groups[stage,name]:
                assert int(c['cached'])==int(c['cache_key'] in seen)
                seen.add(c['cache_key'])
    assert len(seen)==len(set(r['preflight_sha256'] for r in ref))
    frames=sum(int(r['verified_fk']) for r in ref)
    tips=sum(int(r['tip_tcp']) for r in ref)
    print('Separate v0.4.1 program entries, relocations, calls and check requests',summary)
    print('Archived first-group records',len(ref),'FK poses reported',frames,'with tip positions',tips,'distinct checks',len(seen))
    return summary,frames,tips
if __name__=='__main__':reconcile()

