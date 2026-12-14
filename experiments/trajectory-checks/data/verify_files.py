"""Validate the numerical archive without running any simulation or altering its contents."""
from pathlib import Path
import csv,hashlib,sys,re
D=Path(__file__).resolve().parent
if not __debug__:raise RuntimeError('Run without -O. Assertions must be enabled.')
def sha(p):
    d=hashlib.sha256()
    with p.open('rb') as f:
        for b in iter(lambda:f.read(1<<20),b''):d.update(b)
    return d.hexdigest()
def check():
    hashes={}
    for s in (D/'SHA256SUMS.txt').read_text(encoding='utf8').splitlines():
        expected,name=s.split('  ',1)
        assert re.fullmatch('[a-f0-9]{64}',expected) and re.fullmatch('[A-Za-z0-9_.-]+',name)
        assert name not in hashes
        f=D/name
        assert f.is_file() and f.resolve().parent==D and sha(f)==expected,name
        hashes[name]=expected
    required={p.name for p in D.glob('*.py')}|{p.name for p in D.glob('S*_*.csv')}|{'README.md','file_index.csv','DATA_DICTIONARY.md','grid_trace.txt'}
    assert required==set(hashes),sorted(required^set(hashes))
    with (D/'file_index.csv').open(encoding='utf-8-sig',newline='') as f:info=list(csv.DictReader(f))
    assert len(info)==100 and len({r['filename'] for r in info})==len(info)
    count=0
    for i,z in enumerate(info,1):
        name=z['filename']
        assert name.startswith(f'S{i:02d}_') and z['sha256']==hashes[name]
        path=D/name
        assert int(z['bytes'])==path.stat().st_size
        with path.open(encoding='utf-8-sig',newline='') as f:
            rows=csv.reader(f);head=next(rows);n=0
            assert list(dict.fromkeys(head))==head and '' not in head
            assert head==z['fields'].split() and len(head)==int(z['columns'])
            for a in rows:
                n+=1
                assert len(a)==len(head),(name,n)
            assert n==int(z['rows']) and n>0,(name,n,z['rows'])
            count+=n
    print(f'File and structure checks passed. {len(hashes)} file digests, {len(info)} data tables and {count} data rows across all tables.')
    return len(hashes),count
if __name__=='__main__':check()



