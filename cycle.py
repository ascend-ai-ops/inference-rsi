"""One bounded RSI iteration. The scheduler calls this command repeatedly."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid

import comparison
import loop
import offline
import online
import servers
import report

ROOT=loop.ROOT
RUN=ROOT/'runs'
STATE=RUN/'state.json'
LOCK=RUN/'.lock'

def write(path,data):
    with tempfile.NamedTemporaryFile(dir=path.parent,mode='w',delete=False) as f:
        json.dump(data,f,ensure_ascii=False,indent=2,allow_nan=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name,path)

def read(path,default=None):
    return json.loads(path.read_text()) if path.exists() else default

def key(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True).encode()).hexdigest()

def uid():
    return datetime.now(timezone.utc).strftime('r%Y%m%d-%H%M%S-')+uuid.uuid4().hex[:6]

@contextmanager
def locked():
    RUN.mkdir(mode=0o700,exist_ok=True)
    with LOCK.open('a') as f:
        try:
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True

def call(args,path,seconds=120):
    with path.open('w') as f:
        subprocess.run([sys.executable,*args],cwd=ROOT,stdout=f,stderr=subprocess.STDOUT,
                       check=True,timeout=seconds)

def remember(folder,record,files):
    record.update(run=folder.name)
    write(folder/'record.json',record)
    if not (loop.DB/folder.name).exists():
        loop.save(folder.name,{p.name:p for p in files if p.is_file()},record)

def finish(state,folder,report):
    state['last']=folder.name
    state['next']=report['next']
    write(STATE,state)
    print(json.dumps(report,ensure_ascii=False))

def complete(state,job,score):
    folder=RUN/job['id']
    report=dict(kind='online',parent=job['parent'],target=job['name'],decision=score['status'],
                next=score['next'],hypothesis='仅改变图块上传粒度能降低同卡短文本等待',
                change='device_lut → batch_lut',protocol=job['key'],auto_promote=False)
    if score['status']!='invalid':
        report['cross_host']=comparison.comparison(RUN,state.get('done',{}),folder,servers.profiles()[job['name']],score)
        state.setdefault('done',{})[job['key']]=folder.name
        report['change_pct']=score['comparisons']['batch_lut_vs_device_lut']['change_pct']
        state['evidence']=folder.name
    else:
        report['error']=score.get('error','unknown')
        state.setdefault('failed',{})[job['key']]=folder.name
    remember(folder,report,list(folder.glob('*'))+[ROOT/'cycle.py',ROOT/'online.py'])
    state.pop('pending',None)
    finish(state,folder,report)

def resume(state,profiles,wait):
    job=state['pending']
    p=profiles.get(job['name'])
    if not p or key(p)!=job['profile']:
        print('待恢复任务的配置已变化，请核对服务器。')
        return
    deadline=time.monotonic()+wait
    while True:
        try:
            result=online.poll(p,job['id'],RUN/job['id'])
        except (ConnectionError,subprocess.TimeoutExpired) as e:
            print('远程待恢复',job['id'],type(e).__name__)
            return
        except (RuntimeError,ValueError,KeyError,OSError,TypeError,IndexError) as e:
            result=dict(status='invalid',error=str(e)[:200],next='检查采集日志和模板，修复后复测。')
        if result is not None:
            complete(state,job,result)
            return
        if time.monotonic()>=deadline:
            print('远程运行中',job['id'])
            return
        time.sleep(min(10,max(0,deadline-time.monotonic())))

def preflight(folder):
    call(['-m','unittest','discover'],folder/'tests.txt')
    call(['omni/test_candidate.py','--structural'],folder/'structural.json')
    call(['loop.py','status'],folder/'history.txt')
    if (loop.DB/'1216-omni').exists():
        call(['loop.py','replay'],folder/'replay.md')
        call(['mixed.py'],folder/'counterexample.json')

def step(args):
    state=read(STATE,{})
    profiles={} if args.offline else servers.profiles()
    if state.get('pending'):
        return resume(state,profiles,args.wait)
    devices={} if args.offline else {k:servers.probe(k,v) for k,v in profiles.items()}
    if not args.offline:
        write(RUN/'availability.json',devices)
    src=online.bundle()[1]
    software=key({str(p.relative_to(ROOT)):loop.digest(p) for p in
                  [*ROOT.glob('*.py'),*(ROOT/'omni').glob('*.py'),
                   *(ROOT/'ops').glob('*.py'),*(ROOT/'ops').glob('*.json')]})
    prior=state.get('last','1219-mixed' if (loop.DB/'1219-mixed').exists() else 'origin')
    target=None
    for name,info in devices.items():
        if info['state']!='ready':
            continue
        token=key([name,profiles[name],info,src])
        if token in state.get('done',{}) or token in state.get('failed',{}):
            continue
        target=(name,info,token)
        break
    local_key=key([software,src,state.get('evidence'),args.no_network])
    if not target and not args.force and state.get('local_key')==local_key and time.time()-state.get('last_check',0)<21600:
        print('没有新候选或设备变化。', state.get('next',''))
        return
    folder=RUN/uid()
    folder.mkdir(mode=0o700)
    write(folder/'availability.json',devices)
    write(folder/'version.json',dict(software=software,sources=src,parent=prior))
    try:
        preflight(folder)
    except Exception as exc:
        report=dict(kind='preflight',parent=prior,decision='前置校验未通过',error=type(exc).__name__,
                    next='检查本轮测试或历史校验失败原因，在恢复前不部署。')
        remember(folder,report,list(folder.glob('*')))
        finish(state,folder,report)
        raise
    if target:
        name,info,token=target
        job=dict(name=name,key=token,id=folder.name,profile=key(profiles[name]),parent=prior)
        state['pending']=job
        write(STATE,state)
        try:
            online.deploy(profiles[name],info['template'],folder.name,folder)
        except (ConnectionError,subprocess.TimeoutExpired):
            print('传输未确认，下轮只检查同一个任务。')
            return
        except RuntimeError as e:
            return complete(state,job,dict(status='invalid',error=str(e),next='检查工作目录、SSH 权限和部署日志。'))
        return resume(state,profiles,args.wait)
    evidence=RUN/state['evidence'] if state.get('evidence') else None
    analysis=offline.analyze(ROOT,evidence=evidence,network=not args.no_network)
    write(folder/'offline.json',analysis)
    (folder/'offline.md').write_text(offline.render(analysis))
    state.update(local_key=local_key,last_check=time.time())
    search=key([src['norm.c'],loop.digest(ROOT/'omni/local_search.py')])
    fresh_search=state.get('search_key')!=search
    if fresh_search:
        call(['omni/local_search.py','--out',str(folder/'search')],folder/'search.txt')
        state.update(search_key=search,search_id=folder.name)
    result=read(RUN/state['search_id']/'search/result.json')
    assembly=folder/'lookup.s'
    subprocess.run(['cc','-O3','-std=c11','-fPIC','-ffp-contract=off','-S',
                    str(RUN/state['search_id']/'search/lookup.c'),'-o',str(assembly)],
                   check=True,timeout=30)

    if state.get('digest')==analysis['id'] and state.get('last_software')==software:
        write(STATE,state)
        print('无新增证据，不重复计入实验。',folder.name)
        return
    state.update(digest=analysis['id'],last_software=software)
    record=dict(kind='offline',parent=prior,decision=result['decision'] if fresh_search else '复核源码与历史证据，沿用既有微测。',next=analysis['next'],
                network=analysis['network'],source_id=analysis['id'],search_id=state['search_id'],
                limits='仅本机 CPU 微测，昇腾端到端未验证。',auto_promote=False)
    remember(folder,record,[*folder.glob('*'),*(folder/'search').glob('*'),ROOT/'cycle.py',ROOT/'offline.py'])
    finish(state,folder,record)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--offline',action='store_true')
    parser.add_argument('--no-network',action='store_true')
    parser.add_argument('--force',action='store_true',help='refresh offline evidence, never repeat a completed device job')
    parser.add_argument('--wait',type=int,default=0,choices=range(0,1001),metavar='SECONDS')
    args=parser.parse_args()
    if args.no_network:
        args.offline=True
    os.umask(0o077)
    with locked() as acquired:
        if not acquired or (ROOT/'PAUSE').exists():
            print('已在运行或暂停')
            return
        if args.offline and read(STATE,{}).get('pending'):
            print('离线模式不访问进行中的远端任务。')
            return
        try:
            step(args)
        finally:
            report.refresh()

if __name__=='__main__':
    main()
