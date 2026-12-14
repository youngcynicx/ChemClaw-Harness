"""Apply the same independent-audit boundary to the later process simulator in a separate copy."""
from pathlib import Path
import sys,shutil,difflib
S=Path(__file__).resolve().parents[1];M=S/'model41';V=S.parents[1]/'ChemClaw_Harness_v0.4.1'
M.mkdir(exist_ok=True)
for n in ('source','configs','baseline','cad','mjcf','devices','protocols'):
    if not (M/n).exists():shutil.copytree(V/n,M/n)
shutil.copy2(V/'requirements.txt',M/'requirements.txt')
p=Path('source/chemclaw_v032/planning.py')
s=old=(V/p).read_text(encoding='utf8')
s=s.replace('from collections import deque','from collections import deque\nimport os')
s=s.replace('        prepared, preview = [], before','        prepared, preview = [], before\n        audited = 0')
s=s.replace('                preview = after\n            checked =','''                preview = after
                if os.environ.get("CHEM_PREFIX") == "P" and len(prepared) == len(moves)+1:
                    dense_checks += sum(it.motion is not None for it in prepared)
                    for j, validated in audits.inspect(prepared, motion_rejected, check_control=check_control):
                        prepared[j] = replace(prepared[j], motion=validated)
                    audited = len(prepared)
            checked =''')
s=s.replace('            dense_checks += checked','            dense_checks += checked - sum(it.motion is not None for it in prepared[:audited])')
s=s.replace('            for index, validated in audits.inspect(prepared, motion_rejected, check_control=check_control):','            for j, validated in audits.inspect(prepared[audited:], motion_rejected, check_control=check_control):\n                index = audited + j')
assert 'index = audited + j' in s and 'audited = len(prepared)' in s
(M/p).write_text(s,encoding='utf8')
(S/'code/port41.diff').write_text(''.join(difflib.unified_diff(old.splitlines(True),s.splitlines(True),'a/'+p.as_posix(),'b/'+p.as_posix())),encoding='utf8')
print('Local later build ready')
