"""Check personal GitHub Free usage before dispatch. Does not change billing settings."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import urllib.request
import urllib.error

def git(*cmd):
    return subprocess.check_output(['git',*cmd],text=True).strip()

def budget(items):
    if not isinstance(items,list):
        raise ValueError('Missing billing data')
    used=0.
    for x in items:
        if x['unitType']=='gigabyte-hours':
            if x['netAmount'] or x['grossQuantity']>200:
                raise ValueError('Storage allowance requires review')
            continue
        if x['sku'] not in ('actions_linux','actions_linux_arm') or x['netAmount'] or x['grossAmount']<0:
            raise ValueError('Unrecognized or paid usage')
        used+=x['grossAmount']
    # Count public activity as well. Leave headroom for delayed billing and other tasks.
    if not 0<=used<9:
        raise ValueError('Automated dispatch suspended by local usage guard')
    return used

def main():
    parser=argparse.ArgumentParser()
    action=parser.add_mutually_exclusive_group()
    action.add_argument('--dispatch',action='store_true')
    action.add_argument('--status',action='store_true',help='read the workflow and jobs for this exact commit')
    parser.add_argument('--branch',choices=('main','codex/service-ops-ci'),default='main')
    args=parser.parse_args()
    primary=Path(git('rev-parse','--git-common-dir')).resolve().parent
    if not args.status and (Path('PAUSE').exists() or (primary/'PAUSE').exists()):
        print('PAUSED')
        return
    match=re.fullmatch(r'https://github.com/([\w-]+)/inference-rsi(?:\.git)?',git('remote','get-url','origin'))
    if not match:
        raise ValueError('Expected personal HTTPS origin named inference-rsi')
    owner=match[1]
    root='repos/'+owner+'/inference-rsi'
    credential=subprocess.check_output(['git','credential','fill'],input=b'protocol=https\nhost=github.com\n\n',
               env=dict(os.environ,GIT_TERMINAL_PROMPT='0'),timeout=15)
    auth=dict(line.split(b'=',1) for line in credential.splitlines() if b'=' in line)[b'password'].decode()
    def api(path,params=None):
        req=urllib.request.Request('https://api.github.com/'+path,
            data=None if params is None else json.dumps(params).encode(),
            headers={'Authorization':'Bearer '+auth,'Accept':'application/vnd.github+json'})
        with urllib.request.urlopen(req,timeout=25) as r:
            return json.load(r) if r.status!=204 else {}
    user=api('user')
    if user['login']!=owner or user['plan']['name']!='free' or not api(root)['private']:
        raise ValueError('Expected a private personal GitHub Free repository')
    head=git('rev-parse','HEAD')
    workflow=root+'/actions/workflows/omni.yml'
    if args.status:
        runs=api(workflow+'/runs?head_sha='+head+'&per_page=30')['workflow_runs']
        for run in runs:
            if run['head_branch']!=args.branch or run['head_sha']!=head:
                continue
            print(run['html_url'],run['status'],run.get('conclusion'),head)
            for job in api(root+'/actions/runs/'+str(run['id'])+'/jobs')['jobs']:
                print(job['name'],job['status'],job.get('conclusion'),job['html_url'])
                for step in job.get('steps',[]):
                    if step.get('conclusion')=='failure':
                        print('Failed step',step['name'])
            return
        print('No run yet for',head)
        return
    billing=api('users/'+owner+'/settings/billing/usage/summary?product=actions')
    used=budget(billing['usageItems'])
    print('Usage guard (USD, including public activity)',round(used,4))
    if (git('branch','--show-current')!=args.branch or git('status','--porcelain') or
            head!=api(root+'/git/ref/heads/'+args.branch)['object']['sha']):
        raise ValueError('Expected a clean matching local and remote branch')
    jobs=api(root+'/actions/workflows/omni.yml/runs?per_page=30')['workflow_runs']
    if any(r['head_sha']==head or r['status']!='completed' for r in jobs):
        print('Run already submitted or in progress')
        return
    if args.dispatch:
        api(root+'/actions/workflows/omni.yml/dispatches',dict(ref=args.branch))
        print('Submitted',head)

if __name__=='__main__':
    main()
