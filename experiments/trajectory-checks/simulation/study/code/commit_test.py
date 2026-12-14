"""Install a transaction-local membership recheck only in this fixture process."""
from pathlib import Path
import importlib.util,sys,difflib
def install():
    from chemclaw_v032 import store
    original=Path(store.__file__).read_text(encoding='utf8')
    a='''            if (world["world_revision"] != revision or pending or loads(active[0]) != old_plan
                    or set(world["done"]) & set(group["step_ids"])):'''
    b='''            compiled = loads(active[0])
            root = group.get("batch_root")
            members = [g for g in compiled["groups"] if root and g.get("batch_root") == root]
            affected = {sid for g in members for sid in g["step_ids"]}
            if (world["world_revision"] != revision or pending or compiled != old_plan
                    or group not in members or not affected or set(world["done"]) & affected):'''
    assert original.count(a)==1
    text=original.replace(a,b)
    s=Path(__file__).resolve().parents[1]
    (s/'code/store_recheck.diff').write_text(''.join(difflib.unified_diff(original.splitlines(True),text.splitlines(True),
        'a/source/chemclaw_v032/store.py','b/source/chemclaw_v032/store.py')),encoding='utf8')
    p=s/'derived/store_recheck.py'
    p.write_text(text,encoding='utf8')
    spec=importlib.util.spec_from_file_location('chemclaw_v032.store_recheck',p)
    mod=importlib.util.module_from_spec(spec);sys.modules[spec.name]=mod;spec.loader.exec_module(mod)
    store.EventStore.replace_unstarted_schedule=mod.EventStore.replace_unstarted_schedule

