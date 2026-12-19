"""Export a standalone CPU-only summary. No service endpoint is configured on CI."""
import json
import os
from pathlib import Path
import platform
import subprocess
from omni import confirm
from ops.scenarios import smoke
from cycle import RUN, read, write

def main():
    state=read(RUN/'state.json')
    result=read(RUN/state['search_id']/'search/result.json')
    cpu=subprocess.check_output(['lscpu'],text=True,env={**os.environ,'LC_ALL':'C'})
    name=next((s.split(':',1)[1].strip() for s in cpu.splitlines() if s.startswith('Model name:')),'unknown')
    validation=confirm.run(RUN/state['search_id']/'search')
    selected=result['nominee']
    doc=dict(arch=platform.machine(),cpu=name,commit=os.environ.get('GITHUB_SHA'),
             scope=result['scope'],validation={k:v for k,v in validation.items() if k!='raw'},candidate=selected,accepted=result['accepted'],
             holdout=result['holdout'][selected],files=result['files'],decision=result['decision'])
    doc['ops']=smoke()
    write(RUN/'cloud.json',doc)
    print('CPU_ONLY '+json.dumps(doc,ensure_ascii=False))
    with open(os.environ['GITHUB_STEP_SUMMARY'],'a') as f:
        print('## Service review • synthetic SSE',doc['arch'],file=f)
        print('\nCommit',doc['commit'],'\n',file=f)
        for case, outcome in doc['ops']['checks'].items():
            print(f'- {case} → {outcome}',file=f)
        for key in ('receipt_sha256','completion_sha256','rehearsal_sha256'):
            print(f"\n{key} `{doc['ops'][key]}`",file=f)
        print('\nNo deployment or service reward.\n',file=f)
        print('## CPU lookup microbenchmark',name,'\n',file=f)
        print('Candidate',selected,'—',result['decision'],'\n',file=f)
        print('|Input|Median reduction|Faster pairs|\n|---|---:|---:|',file=f)
        for k,v in doc['holdout'].items():
            print(f"|{k}|{v['median_gain_pct']:.2f}%|{v['wins']}/10|",file=f)
        print('\nFixed follow-up route',validation['choice'],'\n',file=f)
        for k,v in validation['summary']['route'].items():
            print(f"- {k}: {v['median_gain_pct']:.2f}% paired median reduction",file=f)
        print('\nSynthetic CPU inputs only. No NPU, model serving or TTFT measurement.',file=f)

if __name__=='__main__':
    main()
