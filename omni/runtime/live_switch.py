"""Isolated benchmark route for a pinned MiniCPM-o processor."""
import copy
import json
from pathlib import Path
import threading
import time

from adapter import create
from affinity14 import AscendImages

d=Path(__file__).resolve().parent

def log(filename,**row):
    with (d/filename).open('a') as out:
        out.write(json.dumps(row)+'\n')

def install(proc,device):
    if device.type!='npu':
        raise RuntimeError('expected an NPU processor')
    original=proc.process_image
    cpu=copy.copy(proc)
    cpu.image_processor=copy.copy(proc.image_processor)
    img=cpu.image_processor
    local=threading.local()

    def measure(*args,**kwargs):
        if not hasattr(local,'fn'):
            local.fn,local.state=create(img)
        local.state[:]=[int(local.tag=='A'),0]
        start=time.monotonic_ns()
        result=local.fn(*args,**kwargs)
        log('cpu.events',tag=local.tag,start=start,end=time.monotonic_ns(),calls=local.state[1])
        return result

    img.preprocess=measure
    routes={m:AscendImages(original,proc.image_processor,device,m) for m in ('device_lut','batch_lut')}

    def process(*args,**kw):
        tag=(d/'variant').read_text().strip()
        local.tag=tag
        f=cpu.process_image if tag in ('N','A') else routes[tag]
        start=time.monotonic_ns()
        result=f(*args,**kw)
        pixels=result['pixel_values'][0]
        log('events',mode=tag,tiles=len(pixels),start=start,end=time.monotonic_ns(),
            device=str(pixels[0].device) if pixels else '-')
        return result
    proc.process_image=process
