"""Interactive SSH profiles. All credentials stay with OpenSSH."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent
PRIVATE = ROOT/'.local'
CONFIG = PRIVATE/'servers.json'

def cpu_list(spec):
    out=set()
    for part in spec.split(','):
        lo,_,hi=part.partition('-')
        a,b=int(lo),int(hi or lo)
        if not 0<=a<=b<65536:
            raise ValueError('Invalid CPU range')
        out.update(range(a,b+1))
    return out

def validate(name, p):
    fields = {'target':r'(?:[a-zA-Z0-9_+.-]+@)?[a-zA-Z0-9][a-zA-Z0-9_.-]*',
              'root':r'/[a-zA-Z0-9_./-]+','arch':r'aarch64|x86_64',
              'auth':r'ask|key','card':r'single|[0-9]+',
              'cpus':r'[0-9,-]+','client':r'[0-9,-]+','template':r'[A-Za-z0-9_-]+'}
    if not re.fullmatch('[a-z][a-z0-9_-]{0,24}',name) or set(p)!=set(fields)|{'port'}:
        raise ValueError('Profile name or keys invalid')
    for k,pattern in fields.items():
        if not isinstance(p[k],str) or not re.fullmatch(pattern,p[k]):
            raise ValueError('Invalid profile field '+k)
    if p['target'].startswith('-') or '..' in p['root'].split('/') or not 1<=int(p['port'])<=65535:
        raise ValueError('Invalid SSH profile')
    if type(p['port'])!=int or cpu_list(p['cpus']) & cpu_list(p['client']):
        raise ValueError('Port must be an integer and CPU sets must not overlap')
    return p

def profiles():
    if not CONFIG.exists():
        return {}
    return {k:validate(k,p) for k,p in json.loads(CONFIG.read_text()).items()}

def configure(name):
    entries=profiles()
    old=entries.get(name,{})
    def ask(key,label,default=''):
        v=old.get(key,default)
        return input(f'{label} [{v}] ').strip() or str(v)
    arch=ask('arch','处理器架构 aarch64 / x86_64','aarch64')
    p=dict(arch=arch,target=ask('target','SSH 目标 user@host 或本机 SSH 别名'),
           port=int(ask('port','端口',22)),auth=ask('auth','认证 ask 开机后手动登录 / key SSH 密钥','ask'),
           root=ask('root','实验根目录绝对路径'),template=ask('template','gilprobe 下的模板目录名或 auto','auto'),
           card=ask('card','可用 NPU 的物理编号，single 要求仅暴露一张卡','single'),
           cpus=ask('cpus','服务 CPU 列表','0-7'),client=ask('client','压测 CPU 列表','8-15'))
    entries[name]=validate(name,p)
    PRIVATE.mkdir(mode=0o700,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=PRIVATE,mode='w',delete=False) as f:
        json.dump(entries,f,indent=2)
    os.replace(f.name,CONFIG)
    print('已保存连接配置。密码由 OpenSSH 交互读取，框架不保存。')

def base(p):
    fingerprint=hashlib.sha256(f"{p['target']}:{p['port']}".encode()).hexdigest()[:16]
    return ['ssh','-S',str(Path.home()/'.ssh'/('rsi-'+fingerprint)),'-p',str(p['port']),
            '-o','ConnectTimeout=8','-o','ServerAliveInterval=15','-o','ServerAliveCountMax=3',
            '-o','ForwardAgent=no','-o','ClearAllForwardings=yes']

def active(p):
    return subprocess.run(base(p)+['-O','check',p['target']],capture_output=True,timeout=10).returncode==0

def remote(p, cmd, data=b'',timeout=30):
    if p['auth']=='ask' and not active(p):
        raise ConnectionError('await_login')
    opts=['-o','BatchMode=yes','-o','StrictHostKeyChecking=yes']
    if p['auth']=='ask':
        opts+=['-o','ProxyCommand=false']  # Never reconnect after a stale master.
    r=subprocess.run(base(p)+opts+[p['target'],cmd],input=data,capture_output=True,timeout=timeout)
    if r.returncode==255:
        raise ConnectionError('ssh_unavailable')
    if r.returncode:
        raise RuntimeError('remote_exit_'+str(r.returncode))
    return r.stdout

def probe(name,p):
    try:
        cmd='python3 - '+shlex.join([p[k] for k in ['root','arch','cpus','client','card','template']])
        data=remote(p,cmd,(ROOT/'omni/probe.py').read_bytes())
        return json.loads(data)
    except (ConnectionError,RuntimeError) as e:
        return {'state':str(e)}
    except (ValueError,OSError,subprocess.TimeoutExpired) as e:
        return {'state':'probe_failed','reason':type(e).__name__}

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['configure','login','logout','probe'])
    parser.add_argument('name',nargs='?')
    args=parser.parse_args()
    name=args.name
    if args.action=='configure':
        configure(name or input('服务器代号，例如 kp 或 x86 ').strip())
    elif args.action=='probe':
        print(json.dumps({k:probe(k,p) for k,p in profiles().items() if name in (None,k)},indent=2))
    else:
        p=profiles()[name]
        if args.action=='login':
            if not active(p):
                subprocess.run(base(p)+['-M','-N','-f','-o','ControlPersist=8h',p['target']],check=True)
            print(probe(name,p))
        else:
            subprocess.run(base(p)+['-O','exit',p['target']],check=True)
