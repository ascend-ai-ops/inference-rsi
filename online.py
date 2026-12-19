"""Isolated, resumable, single-card miniCPM-o experiment."""
import io
import json
from pathlib import Path
import shlex
import tarfile
import time

from loop import ROOT, check, digest
from servers import remote
from omni.score import evaluate

FILES = ('bench.json','mixed.raw','stages.raw','score.json','metadata.txt',
         'verification.txt','card.json','exit.code','runner.log','events','cpu.events')
CODE=ROOT/'omni'

def bundle():
    files = {f:CODE/f for f in ('test_candidate.py','probe.py','bench.py','score.py','experiment.sh')}
    files['affinity14.py']=CODE/'candidate.py'
    files.update({p.name:p for p in (CODE/'runtime').iterdir() if p.is_file()})
    buf=io.BytesIO()
    with tarfile.open(fileobj=buf,mode='w:gz') as tar:
        for name,src in sorted(files.items()):
            tar.add(src,arcname=name)
    return buf.getvalue(),{k:digest(v) for k,v in files.items()}

def collect(data,folder):
    with tarfile.open(fileobj=io.BytesIO(data),mode='r:gz') as tar:
        for member in tar:
            check(member.isfile() and member.name in FILES and member.size<64*1024**2,'unsafe result')
            (folder/member.name).write_bytes(tar.extractfile(member).read())

def verify(folder):
    check((folder/'exit.code').read_text().strip()=='0','remote experiment failed')
    verify=json.loads((folder/'verification.txt').read_text().splitlines()[-1])
    check(verify['status']=='ok' and verify['pinned'] and verify['device']=='npu:0' and
          verify['tiles']==90 and verify['images']==15 and
          verify['sha256']==json.loads((folder/'bundle.json').read_text())['affinity14.py'],
          'device verification failed')
    cfg=json.loads((folder/'bench.json').read_text())
    check(cfg['rounds']==8,'incomplete run')
    waves=[json.loads(l) for l in (folder/'mixed.raw').read_text().splitlines()]
    result=evaluate(cfg,waves)
    check(json.loads(json.dumps(result))==json.loads((folder/'score.json').read_text()),'score drift')
    return result

def deploy(p,template,job,folder):
    import re
    check(re.fullmatch('[a-z0-9-]+',job) and re.fullmatch('[a-zA-Z0-9_-]+',template),'unsafe task')
    folder.mkdir(parents=True,exist_ok=True)
    path=p['root']+'/gilprobe/rsi-'+job
    payload,manifest=bundle()
    (folder/'bundle.json').write_text(json.dumps(manifest,indent=2))
    (folder/'patch.tar.gz').write_bytes(payload)
    args=shlex.join([p[k] for k in ('root','arch','cpus','client','card')]+[template])
    # A lost SSH acknowledgement cannot cause a second launch in the same directory.
    remote(p,f"""set -e
umask 077
mkdir {path}
cd {path}
tar -xzf -
nohup bash -c 'timeout --kill-after=50s 900s bash experiment.sh "$@"; echo $? >finished' worker {args} </dev/null >runner.log 2>&1 &
echo $! >worker.pid
""",payload)

def poll(p,job,folder):
    path=p['root']+'/gilprobe/rsi-'+job
    state=remote(p,f"""cd {shlex.quote(path)} || exit 1
if test -f finished; then echo done
elif test -s worker.pid && kill -0 "$(cat worker.pid)" 2>/dev/null; then echo running
else echo interrupted; fi""").strip()
    if state==b'running':
        return None
    check(state in (b'done',b'interrupted'),'unknown remote state')
    data=remote(p,f"""cd {shlex.quote(path)} || exit 1
for f in {' '.join(FILES)}; do if test -f "$f"; then echo "$f"; fi; done | tar czf - -T -""",timeout=60)
    collect(data,folder)
    return verify(folder)
