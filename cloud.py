"""Check personal GitHub Free usage before dispatch. Does not change billing settings."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import urllib.request
from cloud_evidence import MAX_ARCHIVE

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


def evidence(root, run, head, api, download):
    from cloud_evidence import validate
    from ops.scenarios import smoke
    expected = smoke()
    if (run['head_sha'] != head or run['status'] != 'completed' or
            run['conclusion'] != 'success' or run['event'] != 'workflow_dispatch'):
        raise ValueError('Expected a successful manual run for HEAD')
    path = root+'/actions/runs/'+str(run['id'])
    jobs = api(path+'/jobs')['jobs']
    names = {'omni-ubuntu-24.04', 'omni-ubuntu-24.04-arm'}
    if (len(jobs) != len(names) or {j['name'] for j in jobs} !=
            {'verify ('+n[5:]+')' for n in names} or
            any(j['conclusion'] != 'success' or j['head_sha'] != head for j in jobs)):
        raise ValueError('Incomplete runner matrix')
    items = api(path+'/artifacts')['artifacts']
    if len(items) != len(names) or {a['name'] for a in items} != names:
        raise ValueError('Incomplete artifacts')
    archives = {}
    for item in items:
        if item['expired'] or not 0 < item['size_in_bytes'] <= MAX_ARCHIVE:
            raise ValueError('Artifact unavailable or too large')
        data = download(root+'/actions/artifacts/'+str(int(item['id']))+'/zip')
        digest = item.get('digest')
        if digest and digest != 'sha256:'+hashlib.sha256(data).hexdigest():
            raise ValueError('Artifact digest mismatch')
        archives[item['name']] = data
    verified = validate(archives, head, expected)
    return dict(schema='ops-ci-v1', run=run['html_url'], commit=head, branch=run['head_branch'],
                jobs={j['name']: j['html_url'] for j in jobs}, reports=verified,
                archive_sha256={k:hashlib.sha256(v).hexdigest() for k,v in archives.items()},
                auto_promote=False)


def main():
    parser=argparse.ArgumentParser()
    action=parser.add_mutually_exclusive_group()
    action.add_argument('--dispatch',action='store_true')
    action.add_argument('--status',action='store_true',help='read the workflow and jobs for this exact commit')
    action.add_argument('--verify',action='store_true',help='verify both CI archives against this checkout')
    parser.add_argument('--branch',choices=('main','codex/service-ops-ci'),default='main')
    args=parser.parse_args()
    primary=Path(git('rev-parse','--git-common-dir')).resolve().parent
    if not (args.status or args.verify) and (Path('PAUSE').exists() or (primary/'PAUSE').exists()):
        print('PAUSED')
        return
    if args.verify and (git('branch','--show-current')!=args.branch or git('status','--porcelain')):
        raise ValueError('Verify from a clean checkout of the selected branch')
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
            headers={'Accept':'application/vnd.github+json'})
        req.add_unredirected_header('Authorization','Bearer '+auth)
        with urllib.request.urlopen(req,timeout=25) as r:
            return json.load(r) if r.status!=204 else {}
    def download(path):
        req=urllib.request.Request('https://api.github.com/'+path)
        # GitHub redirects archive requests to signed storage URLs.
        req.add_unredirected_header('Authorization','Bearer '+auth)
        with urllib.request.urlopen(req,timeout=40) as response:
            payload=response.read(MAX_ARCHIVE+1)
        if len(payload)>MAX_ARCHIVE:
            raise ValueError('Artifact exceeds download limit')
        return payload
    user=api('user')
    if user['login']!=owner or user['plan']['name']!='free' or not api(root)['private']:
        raise ValueError('Expected a private personal GitHub Free repository')
    head=git('rev-parse','HEAD')
    workflow=root+'/actions/workflows/omni.yml'
    if args.status or args.verify:
        runs=api(workflow+'/runs?head_sha='+head+'&per_page=30')['workflow_runs']
        for run in runs:
            if run['head_branch']!=args.branch or run['head_sha']!=head:
                continue
            if args.verify:
                print(json.dumps(evidence(root,run,head,api,download),ensure_ascii=False,indent=2))
                return
            print(run['html_url'],run['status'],run.get('conclusion'),head)
            for job in api(root+'/actions/runs/'+str(run['id'])+'/jobs')['jobs']:
                print(job['name'],job['status'],job.get('conclusion'),job['html_url'])
                for step in job.get('steps',[]):
                    if step.get('conclusion')=='failure':
                        print('Failed step',step['name'])
            return
        if args.verify:
            raise ValueError('Missing CI evidence for this commit')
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
