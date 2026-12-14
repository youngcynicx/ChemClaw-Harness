"""First archived B2 searches on one continuous workcell, at three program entries.
Only the planning call is repeated. Never applies a motion. Run in a clean process.
"""
from pathlib import Path
import sys,os,shutil,re,time,copy,csv,json,hashlib,gzip,difflib
S=Path(__file__).resolve().parents[1];M=S/'handoff/model'
V=S.parents[1]/'ChemClaw_Harness_v0.4.1'
T=S/'raw/handoff';T.mkdir(parents=True,exist_ok=True)
src=V/'evidence/long-tip-final/cross-material/runs'
names=['ZIF8-41E9D10F43994798','SIM-BC5B388CDE684EA9','ZIF8-11264C90DE7A46CD']
p=Path('source/chemclaw_v032/planning.py')
def sha(b):return hashlib.sha256(b).hexdigest()
def read(x):return json.loads(Path(x).read_bytes())
def digest(x):return sha(json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False).encode())
def build():
    M.mkdir(exist_ok=True,parents=True)
    for name in ('source','configs','baseline','cad','mjcf','devices','protocols'):
        if not (M/name).exists():shutil.copytree(V/name,M/name,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    a=s=(V/p).read_text(encoding='utf8')
    def change(old,new):
        nonlocal s
        assert s.count(old)==1,old
        s=s.replace(old,new)
    change('from collections import deque','from collections import deque\nimport os')
    change('        prepared, preview = [], before','        prepared, preview = [], before\n        done_checks = 0')
    change('                preview = after\n            checked =','''                preview = after
                test = os.environ.get("CHEM_HANDOFF", "L")
                if motion is not None and (test == "E" or test == "S" and len(prepared) in {1,2,3} or
                                           test == "P" and len(prepared) == len(moves) + 1):
                    dense_checks += sum(z.motion is not None for z in prepared[done_checks:])
                    for offset, validated in audits.inspect(prepared[done_checks:], motion_rejected, check_control=check_control):
                        j = done_checks + offset
                        prepared[j] = replace(prepared[j], motion=validated)
                    done_checks = len(prepared)
            checked =''')
    change('            dense_checks += checked','            dense_checks += checked - sum(x.motion is not None for x in prepared[:done_checks])')
    change('            for index, validated in audits.inspect(prepared, motion_rejected, check_control=check_control):','            for offset, validated in audits.inspect(prepared[done_checks:], motion_rejected, check_control=check_control):\n                index = done_checks + offset')
    if (M/p).read_text(encoding='utf8')!=s:
        assert (M/p).read_text(encoding='utf8')==a
        (M/p).write_text(s,encoding='utf8')
    diff=''.join(difflib.unified_diff(a.splitlines(True),s.splitlines(True),'a/'+p.as_posix(),'b/'+p.as_posix()))
    (T/'changes.diff').write_text(diff,encoding='utf8')
    print('New planning module in isolated offline workcell',sha((M/p).read_bytes()),flush=True)
if __name__=='__main__' and 'prepare' in sys.argv:build()
sys.path.insert(0,str(M/'source'))
from chemclaw_v032.planning import plan_group,STATE_ONLY_SKILLS
from chemclaw_v032.store import replay
from chemclaw_v032.motion import MotionBackend,MotionRejected,trace_fingerprint
from chemclaw_v032.runtime import write_json
from chemclaw_v032.protocol import Rejected
from roots import AuditSequence
import chemclaw_v032,mujoco,numpy
assert Path(chemclaw_v032.__file__).resolve().is_relative_to(M)
def events(folder):
    with (folder/'events.jsonl').open(encoding='utf8') as f:
        for line in f:yield json.loads(line)
def entry(z):
    folder=src/names[z-1]
    e=events(folder)
    header=[next(e) for _ in range(3)]
    t=header[-1]
    assert t['seq']==3 and t['kind']=='layout.planning' and t['group_id']=='WORK-01'
    plan=read(folder/'protocol.json');layout=read(folder/'layout.json')
    w=replay(header)
    assert w['motion_policy']=='continuous' and w['world_revision']==[0,317,900][z-1]
    assert w['run_id']==t['run_id']==folder.name
    assert t['campaign_ordinal']==z and w['layout_id']==layout['layout_id']=='shared_v041'
    assert plan['campaign_schedule']['strategy']=='B2'
    g=plan['groups'][0]
    assert g['id']==t['group_id'] and not set(g['step_ids'])&set(w['done'])
    assert all(x in w['done'] for x in g['requires'])
    assert all(r['kind'] not in STATE_ONLY_SKILLS for r in plan['steps'] if r['id'] in g['step_ids'])
    limits=plan['devices']['planning']
    assert limits['max_preflights_per_group']==360 and limits['max_layout_candidates']==16
    assert read(folder/'initial-readback.json')['scene_sha256']==w['scene_sha256']
    val=[]
    for u in e:
        if u['kind']=='layout.selected':
            d=u['decision'];break
        if u['kind']=='layout.skill_preflight_verified':val.append(u['candidate']['step_id'])
        assert u['kind'] not in ('schedule.batch_replanned','campaign.failed','skill.intent')
    assert d['world_revision']==w['world_revision'] and d['candidates']==1
    assert len(val)==len(g['step_ids'])+len(d['relocations'])
    assert val[len(d['relocations']):]==g['step_ids']
    summary=dict(stage=z,case=folder.name,protocol=plan['protocol_id'],group=g['id'],program_steps=len(g['step_ids']),
                  layout_id=w['layout_id'],entry_seq=t['seq'],world_revision=w['world_revision'],
                  physical_state=w['physical_state'],before_sha256=digest(w),scene_sha256=w['scene_sha256'],
                  program_sha256=digest(plan),layout_sha256=digest(layout),event_header_sha256=digest(header),
                  planner_sha256=sha((M/p).read_bytes()),original_sha256=sha((V/p).read_bytes()),
                  overlay_sha256=sha((T/'changes.diff').read_bytes()),numpy=numpy.__version__,mujoco=mujoco.__version__,
                  policy=w['motion_policy'],reference_policy=d['transfer_policy'],reference_fallback=int(d['home_fallback']),
                  reference_C=d['candidates'],reference_G=d['preflights'],reference_event=u['seq'],
                  reference_moves=len(d['relocations']),max_moves=d['relocation_budget'],entry_match=1,
                  cap_G=limits['max_preflights_per_group'],cap_C=limits['max_layout_candidates'])
    return summary,plan,layout,w,g,d,val,e
def read_history(z,deep=False):
    summary,plan,layout,w,g,d,val,it=entry(z)
    root=src/summary['case']
    refs=[]
    if deep:
        from chemclaw_v032.motion import load_frame,L_ANCHOR
        b=MotionBackend(w['layout_id'])
        assert b.scene_sha256==summary['scene_sha256']
        model=b.scene.model;live=mujoco.MjData(model)
    for t in it:
        if not t.get('trajectory'):continue
        j=len(refs)+1
        assert val[j-1]==t['step_id'] and t['run_id']==root.name and t['status']=='committed'
        au=t['audit']
        assert au['status']=='passed' and au['applied_proof']=='applied_identity_matches_dense_preflight'
        path=(root/t['trajectory']).resolve(strict=True)
        assert path.is_relative_to((root/'trajectories').resolve())
        ref=dict(stage=z,index=j,case=root.name,event=t['seq'],step=t['step_id'],duration_s=t['duration_s'],
                 scene_sha256=summary['scene_sha256'],preflight_sha256=au['dense_preflight_sha256'],
                 compressed_sha256=t['trajectory_sha256'],base_samples=au['original_samples'],
                 extra_samples=au['interpolated_samples'])
        if deep:
            raw=path.read_bytes()
            assert sha(raw)==ref['compressed_sha256']
            doc=json.loads(gzip.decompress(raw))
            frames=doc['frames']
            assert doc['run_id']==root.name and doc['transaction_id']==t['transaction_id'] and doc['step_id']==t['step_id']
            assert doc['scene_sha256']==ref['scene_sha256']
            assert len(frames)==int(ref['base_samples']) and abs(t['duration_s']-frames[-1]['t_s'])<1e-9
            # The v0.4.1 executor adds two readbacks after preflight. Verify both
            # before omitting them from the hash of the pre-execution content.
            pipette=0
            for frm in frames:
                load_frame(model,live,frm)
                assert frm['body_readback_sha256']==b.readback_digest(live)
                for side in b.scene.arm_qpos:
                    assert b.scene.tcp(live,side).tolist()==frm['tcp_readback'][side]
                attached=any(link['anchor_body']==L_ANCHOR for link in frm['attachments'].values())
                assert attached==('pipette_working_tcp_readback' in frm)
                if attached:
                    assert live.site('L_long_tcp').xpos.tolist()==frm['pipette_working_tcp_readback']
                    pipette+=1
            ref.update(verified_fk=len(frames),tip_tcp=pipette)
            fp=trace_fingerprint([{k:v for k,v in frm.items() if k not in ('tcp_readback','pipette_working_tcp_readback')} for frm in frames])
            assert doc['preflight']['dense_preflight_sha256']==ref['preflight_sha256']==fp
            ref['frames_sha256']=digest(frames)
        refs.append(ref)
        if j==len(val):break
    assert len(refs)==len(val)
    return refs
def archived(z):
    out=T/f'entry-{z}.json'
    if not out.exists():
        refs=read_history(z,True)
        write_json(out,refs)
        print(time.strftime('%T'),'archived entry',z,len(refs),'applied readbacks decoded',flush=True)
    return read(out)
class Stages(AuditSequence):
    def inspect(self,items,motion_rejected,*,check_control=None):
        n=sum(t.motion is not None for t in items)
        if n:
            self.blocks.append(n)
            self.units.extend([len(self.blocks)]*n)
        yield from super().inspect(items,motion_rejected,check_control=check_control)
def run(z,gate):
    assert gate in ('L','P','E','S')
    info,plan,layout,w,g,d,required,it=entry(z)
    dest=T/f'entry-{z}-{gate}.json'
    if dest.is_file():
        data=read(dest)
        assert all(data['summary'][k]==v for k,v in info.items())
        return data
    expected=read_history(z)
    os.environ['CHEM_HANDOFF']=gate
    backend=MotionBackend(w['layout_id'])
    assert backend.scene_sha256==info['scene_sha256']
    rejected=[];generated=[];offers=[];checks=[]
    generate=backend.generate
    def call(step,before,after,**kwargs):
        rec=dict(stage=z,rule=gate,index=len(generated)+1,step=step['id'],kind=step['kind'],
                 policy='continuous' if kwargs.get('continuous') else 'home',duration_s='',preflight_sha256='')
        generated.append(rec)
        obj=generate(step,before,after,**kwargs)
        rec.update(duration_s=obj.frames[-1]['t_s'],preflight_sha256=trace_fingerprint(obj.frames))
        if len(generated)%10==0:print(time.strftime('%T'),'stage',z,gate,'generated',len(generated),flush=True)
        return obj
    backend.generate=call
    def capture(phase,record):
        if phase=='rejected':
            rejected.append({k:v for k,v in record.items() if k!='details'})
    print(time.strftime('%T'),'start archived projection',z,gate,flush=True)
    with Stages(backend,1,backend.scene_sha256,T/'receipts') as audits:
        audits.records=checks;audits.blocks=[];audits.units=offers
        try:
            route,decision=plan_group(w,g,plan,layout,backend,MotionRejected,audits=audits,progress=capture)
            solution=True;reason='accepted'
        except Rejected as exc:
            solution=False;reason=exc.reason
            route=[];decision=exc.details
        assert digest(w)==info['before_sha256']
        acc=[[a.step['id'],a.motion.audit['dense_preflight_sha256'],a.motion.frames[-1]['t_s']] for a in route]
        ref=[[r['step'],r['preflight_sha256'],r['duration_s']] for r in expected]
        matching=(len(acc)==len(ref) and all(a[:2]==b[:2] and abs(a[2]-b[2])<1e-9 for a,b in zip(acc,ref)))
        choices=decision.get('relocations',[])
        policy=decision.get('transfer_policy','')
        # Do not silently substitute the archived count or program on disagreement.
        entry_info=dict(**info,rule=gate,accepted=int(solution),reason=reason,C=decision.get('candidates',''),
                        attempts=len(rejected)+int(solution),rejected=len(rejected),G=len(generated),A=len(checks),
                        offered=len(offers),blocks=len(audits.blocks),block_sizes=' '.join(map(str,audits.blocks)),
                        cache_hits=sum(t['hit'] for t in checks),policy_used=policy,fallback=int(decision.get('home_fallback',False)),
                        moves=len(choices),placement_match=int(choices==d['relocations'] and decision.get('layout')==d['layout']),
                        selected=len(acc),prefix_sha256=digest(acc),reference_sha256=digest(ref),matched=int(matching))
        if json.loads(json.dumps(choices))==d['relocations'] and decision.get('layout')==d['layout']:
            entry_info['placement_match']=1
        assert len(generated)==decision.get('preflights',len(generated))
        for r in generated:
            r.update(block='',cached='',cache_key='',base_samples='',extra_samples='',passed='')
        if len(generated)==len(checks)==len(offers):
            for rec,check,b in zip(generated,checks,offers):
                assert rec['step']==check['step'] and rec['preflight_sha256']==check['trace']
                rec.update(block=b,cached=int(check['hit']),cache_key=check['cache'],base_samples=check['n'],
                           extra_samples=check['extra'],passed=int(check['ok']))
    obj=dict(summary=entry_info,generated=generated,rejections=rejected,selected=acc,checks=checks)
    write_json(dest,obj)
    print(time.strftime('%T'),'stage',z,gate,'accepted',int(solution),len(generated),len(checks),
          'matched',entry_info['matched'],'placement',entry_info['placement_match'],'blocks',audits.blocks[:6],flush=True)
    return obj
def output(n,label,rows):
    path=S.parent/'paper/supplement'/f'S{n}_{label}.csv'
    with path.open('w',encoding='utf-8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=rows[0].keys());writer.writeheader();writer.writerows(rows)
def collect():
    projected=[read(T/f'entry-{z}-{gate}.json') for z in [1,2,3] for gate in 'LPES']
    refs=[r for z in [1,2,3] for r in read(T/f'entry-{z}.json')]
    output(75,'handoff_searches',[t['summary'] for t in projected])
    output(76,'handoff_reference',refs)
    output(77,'handoff_calls',[c for r in projected for c in r['generated']])
    print('Reference paths',len(refs),'plans',len(projected),'G total',sum(r['summary']['G'] for r in projected))
if __name__=='__main__':
    if 'history' in sys.argv:
        for z in (1,2,3):archived(z)
    if 'search' in sys.argv:
        for z,order in zip((2,3,1),('LPES','ESPL','PLES')):
            for gate in order:run(z,gate)
    if 'join' in sys.argv:collect()

