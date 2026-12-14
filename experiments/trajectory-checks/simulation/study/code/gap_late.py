"""One additional cold campaign. Extend L, keeping the positive-pair test used by P.
This is a post hoc control on the same initial layout as S54.
"""
from pathlib import Path
import sys,json,shutil
from anchors import read,save,table,sha
import positive
from positive import S,full,measure,limit,target,CandidateAudits,out
T=S/'positive_late'
key='split-B1-L-3-1080-16'
root=T/'raw/full'/key
data=T/'observations'
def configure():
    data.mkdir(exist_ok=True,parents=True)
    positive.data=data
    assert limit==.10
    assert sha(Path(positive.__file__).read_bytes())==read(S/'positive_checked/spec.json')['code_sha256']
def trial():
    configure()
    if (root/'validation.json').is_file():
        print('Already complete.')
        return
    assert not (root/'settings.json').exists(),'Use a fresh copy for a new request.'
    (T/'code').mkdir(exist_ok=True)
    shutil.copy2(S/'code/overlay.diff',T/'code/overlay.diff')
    (T/'spec.json').write_text(json.dumps(dict(proposal='Split, B1, L, original order',predicate='positive support gap in sampled W32 body / W64 cap',
        threshold_mm=limit,measurement_sha256=sha(Path(positive.__file__).read_bytes()),code_sha256=sha(Path(__file__).read_bytes()),workers=3)),encoding='utf8')
    original=CandidateAudits.inspect;seen=[]
    def guard(self,items,motion_rejected,*,check_control=None):
        for j,motion in original(self,items,motion_rejected,check_control=check_control):
            if items[j].step['id']==target:
                row=measure(self.backend.scene,motion.frames,len(seen)+1,1)
                seen.append(row)
                if not row['at_least_0p1']:
                    raise motion_rejected("Additional projected separation below 0.10 mm",
                         {'step_id':target,'kind':'extra_positive_separation','bound_mm':row['minimum_bound_mm'],'trace':row['trace']})
            yield j,motion
    CandidateAudits.inspect=guard
    full.S=T
    full.run(key,3)
    assert seen
if __name__=='__main__':
    if sys.argv[1]=='trial':trial()
