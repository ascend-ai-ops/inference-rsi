"""Pinned MiniCPM-o call path. Compile in memory, never rewrite the checkout."""
from __future__ import annotations

import ast
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from hashlib import sha256
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace as NS
from urllib.parse import urlparse

from omni import capacity, text_route
from omni.capacity import require


FILES=('models/minicpm_o/components/preprocessor.py','models/minicpm_o/prompt_frontend.py',
       'models/minicpm_o/payload_types.py','preprocessing/cache_key.py',
       'preprocessing/image.py','preprocessing/video.py','preprocessing/audio.py')
PIN='f1e7a32b60cb476e1402834e4feaf797439bb8bf3531d8b4787db74aa32c4427'
MEDIA=['file:///synthetic/first','file:///synthetic/second']
PROMPT='synthetic prompt'
GUARD='if self.cancelled(payload): return payload'


def digest(value):
    return sha256(json.dumps(value,separators=(',',':')).encode()).hexdigest()


def sources(root):
    _,scheduler=capacity.sources(root)
    data={k:(capacity.source_dir(root)/k).read_bytes() for k in FILES}
    fingerprint=sha256(b''.join(k.encode()+b'\0'+sha256(v).digest() for k,v in data.items())).hexdigest()
    require(fingerprint==PIN)
    pins=dict(preprocessing=fingerprint,entry=text_route.PIN,version=scheduler['version'],
              scheduler=scheduler['fingerprint'])
    return data,pins


def inject(node):
    copy=deepcopy(node)
    i,=[i for i,stmt in enumerate(copy.body) if isinstance(stmt,ast.Assign)
        and isinstance(stmt.value,ast.Call) and isinstance(stmt.value.func,ast.Attribute)
        and stmt.value.func.attr=='processor' and isinstance(stmt.value.func.value,ast.Name)
        and stmt.value.func.value.id=='self']
    require(getattr(copy.body[i-1].targets[0],'id',None)=='prompt_text')
    copy.body.insert(i,ast.parse(GUARD).body[0])
    return copy


def keyword_class(*,kw_only):
    # The 3.9 runner predates dataclass(kw_only=True). All arguments at the
    # pinned call site are keywords. Keep this constraint in the compatibility path.
    require(kw_only is True)
    if sys.version_info>=(3,10):
        return dataclass(kw_only=True)

    def wrap(cls):
        cls=dataclass(cls)
        init=cls.__init__
        def by_name(self,**kw):
            init(self,**kw)
        cls.__init__=by_name
        return cls
    return wrap


class ProbeIds(list):
    def to(self,*,dtype):
        require(dtype=='long')
        return list(self)


def processor_output():
    return dict(input_ids=[ProbeIds([3,4])],image_bound=[[[0,1],[1,2]]],
                pixel_values=[[['a'],['b']]],tgt_sizes=[[[1,1],[1,2]]])


@contextmanager
def functions(data,load,guarded):
    # Synthetic media identifiers take the original non-cacheable file URL
    # branch. No network, filesystem media access or tensor library is needed.
    async def audio(value,*,target_sr):
        require(not value and target_sr==16000)
        return []

    ns=dict(__name__=__name__,__package__=__name__,dataclass=keyword_class,field=field,
            ensure_image_list_async=load,ensure_audio_list_async=audio,urlparse=urlparse,
            Path=Path,torch=NS(long='long',ones_like=lambda ids:[1]*len(ids)))
    for index,names in [(3,('is_url_like','hash_media_item','compute_media_cache_key')),
                        (4,('compute_image_cache_key',)),(5,('compute_video_cache_key',)),
                        (6,('compute_audio_cache_key',)),(2,('MiniCPMOPipelineState',)),
                        (1,('first_batch_item',)),
                        (0,('should_use_tts_template','render_chat_template','preprocess_multimodal'))]:
        tree=ast.parse(data[FILES[index]])
        for name in names:
            node,=[n for n in ast.walk(tree) if isinstance(n,(ast.ClassDef,ast.FunctionDef,ast.AsyncFunctionDef))
                   and n.name==name]
            if guarded and name=='preprocess_multimodal':
                node=inject(node)
            exec(compile(ast.Module(body=[node],type_ignores=[]),FILES[index],'exec'),ns)
    # Resolve compute_audio_cache_key's relative import to the same pinned function.
    name=__name__+'.cache_key'
    require(name not in sys.modules)
    module=ModuleType(name)
    module.compute_media_cache_key=ns['compute_media_cache_key']
    sys.modules[name]=module
    try:
        yield ns
    finally:
        del sys.modules[name]
