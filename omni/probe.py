"""Read-only Ascend probe sent over stdin. No torch import or card allocation."""
import json
from pathlib import Path
import platform
import os
import re
import shutil
import subprocess
import sys

def idle_card(text,allowed):
    rows=re.findall(r'^\|\s*(\d+)\s+([\w-]+)\s*\|\s*([\w-]+)\s*\|', text,re.M)
    if not rows or len(rows)!=1:
        return dict(state='ambiguous_card_map')
    num,model,health=rows[0]
    if allowed not in ('single',num):
        return dict(state='card_mismatch')
    if health!='OK':
        return dict(state='unhealthy')
    if not re.search(r'No running processes found in NPU\s+'+num+r'\b',text):
        return dict(state='busy_or_unknown')
    if re.search(r'\|\s*\d+\s+\d+\s*\|\s*\d+\s*\|',text):
        return dict(state='busy_or_unknown')
    mem=re.search(r'\|\s*\d+\s*\|\s*[\da-fA-F:.]+\s*\|\s*(\d+)\s+.*?([0-9]+)\s*/\s*([0-9]+)\s*\|',text)
    if not mem or int(mem[1]) or int(mem[2])>0.1*int(mem[3]):
        return dict(state='busy_or_unknown')
    return dict(state='ready',physical=num,device=model)

def probe(root,arch,cpus,client,card,template):
    if platform.machine()!=arch:
        return dict(state='arch_mismatch')
    if not shutil.which('npu-smi'):
        return dict(state='no_npu_tool')
    r=subprocess.run(['npu-smi','info'],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=12,text=True)
    if r.returncode:
        return dict(state='npu_unavailable')
    status=idle_card(r.stdout,card)
    if status['state']!='ready':
        return status
    for group in [cpus,client]:
        if subprocess.run(['taskset','-c',group,'true'],capture_output=True).returncode:
            return dict(state='cpu_unavailable')
    root=Path(root)
    for path in ('gilprobe','native-site','ab/py-pgo/bin/python','venv/bin/python','models/MiniCPM-o-4_5/processing_minicpmo.py'):
        if not (root/path).exists():
            return dict(state='missing_environment',missing=path)
    if shutil.disk_usage(root).free<2*1024**3:
        return dict(state='low_disk')
    for t in (['size16E','full14','fusion16'] if template=='auto' else [template]):
        d=root/'gilprobe'/t
        proc=d/'sglang_omni/models/minicpm_o/components/preprocessor.py'
        if proc.is_file() and 'from live_switch import install' in proc.read_text() and all((d/f).is_file() for f in ['omni_meter.py','mode']):
            return dict(status,template=t,arch=arch)
    return dict(state='missing_instrumented_template')

if __name__=='__main__':
    print(json.dumps(probe(*sys.argv[1:])))
