"""Fail closed at the scheduler input. Replay the pinned MiniCPM-o media branches."""
from __future__ import annotations
import argparse
import ast
import asyncio
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace as NS

if __package__:
    from .text_route_check import verify
else:
    from text_route_check import verify

FILES=('pipeline/stage/runtime.py','proto/request.py','scheduling/message.py','client/client.py',
       'models/minicpm_o/components/preprocessor.py','models/minicpm_o/prompt_frontend.py',
       'models/minicpm_o/stages.py','models/minicpm_o/video_frontend.py','client/types.py')
PIN='8adfff28dc6f2af0a960beb227dac10c1f0edd5bbaaaadd36a05380f2b740788'
LIMITS=('本机普通 CPU。仅验证固定版本聊天入口的合成输入，在媒体读取、转写、模板或分词前截断。'
        '没有解码媒体或加载模型。未覆盖原生数组、会话、全部客户端选项、鲲鹏或服务 TTFT。')


def location(root):
    return root.parent/'repos/sglang-omni/sglang_omni'


def text_only(request):
    """Only admit unambiguous plain strings. Unknown request extensions stay shared."""
    p=request.params
    if (type(p) is not dict or set(p)-{'stream','stop','stop_token_ids'}
            or type(p.get('stream',False)) is not bool
            or p.get('stop',[])!=[] or p.get('stop_token_ids',[])!=[]):
        return False
    meta=request.metadata
    if type(meta) is not dict or set(meta)-{'model','output_modalities'}:
        return False
    if type(meta.get('model','')) is not str or meta.get('output_modalities',['text'])!=['text']:
        return False
    data=request.inputs
    if type(data) is str:
        return bool(data.strip())
    if type(data) is dict and set(data)=={'messages'}:
        data=data['messages']
    return type(data) is list and bool(data) and all(
        type(m) is dict and set(m)=={'role','content'} and type(m['role']) is str
        and m['role'] in ('system','user','assistant')
        and type(m['content']) is str and bool(m['content'].strip()) for m in data)


class Boundary(Exception):
    pass


def stop(kind):
    def boundary(*args,**kwargs):
        raise Boundary(kind)
    return boundary


def multimodal(*args,**kwargs):
    active=[k for k in ('image','audio','video') if kwargs['raw_'+k+'s']]
    raise Boundary(active[0] if len(active)==1 else 'mixed')


class Options:
    # The corpus does not set decoding options. Reject any extension here.
    @classmethod
    def model_validate(cls,data):
        if any(k.startswith('video_') or k=='use_audio_in_video' for k in data):
            raise RuntimeError('video option outside fixture domain')
        return cls()


def reference(root):
    source={name:(location(root)/name).read_bytes() for name in FILES}
    if sha256(b''.join(k.encode()+b'\0'+sha256(v).digest() for k,v in source.items())).hexdigest()!=PIN:
        raise ValueError('source changed')
    trees=[ast.parse(data) for data in source.values()]
    namespace=dict(__name__=__name__,dataclass=dataclass,field=field,Mapping=Mapping,
                   find_session_operation=lambda metadata:None,_emit_event=lambda **kw:None,
                   VideoProcessingOptions=Options,render_ordered_chat=stop('inline'),
                   tts_read_prompt=stop('tts'),torch=NS(tensor=stop('tokens'),long=None),
                   Image=NS(Image=()),np=NS(ndarray=()))
    # JSON lists and dictionaries cannot be PIL images or ndarrays. No foreign
    # objects are allowed into message content. The upload case is top-level bytes.
    lines={}
    for index,names in [(1,['OmniRequest','StagePayload']),(2,['IncomingMessage']),
                        (0,['execute']),(8,['Message','SamplingParams','GenerateRequest']),(3,['extract_inputs','build_params','build_omni_request']),(4,['preprocess_request','render_chat_template']),
                        (5,['has_inline_media','normalize_message_contents'])]:
        for name in names:
            matches=[node for node in ast.walk(trees[index])
                     if isinstance(node,(ast.ClassDef,ast.FunctionDef,ast.AsyncFunctionDef)) and node.name==name]
            node,=matches
            lines[name]=[FILES[index],node.lineno,node.end_lineno]
            exec(compile(ast.Module(body=[node],type_ignores=[]),FILES[index],'exec'),namespace)
    for field_name in ('video_fps','video_max_frames','video_min_pixels','video_max_pixels','video_total_pixels'):
        setattr(Options,field_name,None)
    return namespace,lines


def corpus(ns):
    def msg(content):
        return {'role':'user','content':content}
    def chat(content):
        return [msg(content)]
    def part(kind):
        return {'type':kind,kind:{'url':'fixture'}}
    base=chat('hello')
    plain={'type':'text','text':'hello'}
    for data in ['hello',base,[{'role':'system','content':'answer'},*base],{'messages':base},
                 chat([plain]),chat(['hello',plain]),[1,2],None,{},[],[{}],['hello'],chat(None),
                 chat('  '),chat([{'type':'text'}]),chat([[part('image_url')]]),
                 chat([{'type':'unknown'}]),chat([{'type':'text','text':'x','image_url':'fixture'}]),
                 [{'content':'hello'}],[dict(msg('x'),images=['fixture'])],
                 {'messages':base,'video':None},{'messages':base,'images':[]},
                 {'messages':base,'videos':[],'video':'fixture'},
                 {'messages':base,'image':'fixture'},{'messages':base,'audio_bytes':b'x'},
                 {'messages':base,'audio':'fixture','videos':['fixture'],'images':['fixture']},
                 {'messages':chat([part('image_url')]),'audios':['fixture']},
                 chat([plain,part('image_url'),part('audio_url')]),
                 [msg([part('video_url')]),*base],
                 chat([{'type':'input_audio','input_audio':{'format':'wav','data':'AA=='}}])]:
        yield data,{},{}
    for key in ('images','audio','audios','video','videos'):
        yield {'messages':base,key:['fixture']},{},{}
    for kind in ('image_url','audio_url','video_url'):
        yield chat([plain,part(kind)]),{},{}
    for meta in ({'images':['fixture']},{'audios':['fixture']},{'videos':['fixture']},{}):
        client=ns['GenerateRequest'](messages=[ns['Message']('user','hello')],metadata=meta)
        request=ns['build_omni_request'].__func__(client)
        yield request.inputs,request.params,request.metadata
    yield base,{},dict(model='fixture',output_modalities=['text'])
    yield base,{'ref_audio':b'x'},{}
    yield base,{},dict(audio_config={'ref_audio':'fixture'})
    yield 'hello',{},dict(task='tts')
    yield {'messages':None},{},{}


async def replay(root):
    ns,lines=reference(root)
    proc=NS(speech_to_text_inputs=stop('audio_bytes'),preprocess_multimodal=multimodal,
            tokenizer=NS(apply_chat_template=stop('template')),should_use_tts_template=lambda p:False)
    def template(messages,**kwargs):
        proc.template_input=messages
        ns['render_chat_template'](proc,messages,**kwargs)
        raise Boundary('template')
    proc.render_chat_template=template
    rows=[]
    visible=[]
    boundaries={}
    for index,(data,params,meta) in enumerate(corpus(ns),1):
        payload=ns['StagePayload']('same',ns['OmniRequest'](deepcopy(data),params,meta),None)
        inbox=[]
        stage=NS(aborted=set(),role='solo',name='preprocessing',scheduler=NS(enqueue=inbox.append))
        await ns['execute'](stage,payload)
        message,=inbox
        if message.type!='new_request' or message.data is not payload:
            raise ValueError('unexpected entry')
        request=message.data.request
        if (request.inputs,request.params,request.metadata)!=(data,params,meta):
            raise ValueError('input drift at admission')
        visible.append(repr((request.inputs,request.params,request.metadata)))
        lane='text' if text_only(request) else 'ordinary'
        proc.template_input=None
        try:
            await ns['preprocess_request'](proc,payload)
            raise RuntimeError('unexpected decoder entry')
        except Boundary as exc:
            ref=exc.args[0]
        except ValueError:
            ref='invalid'
        ambiguous=False
        if ref=='template':
            ref='text'
            # Audit information lost or ignored during text normalization.
            # The real preprocessor supplies [] when the messages key is absent.
            messages=proc.template_input
            normalized=ns['normalize_message_contents'](messages)
            ambiguous=bool(params not in ({}, {'stream':True,'stop':[],'stop_token_ids':[]}) or set(meta)-{'model','output_modalities'} or not normalized
                or (isinstance(data,dict) and len(data)!=1))
            if isinstance(normalized,list):
                for before,after in zip(messages,normalized):
                    ambiguous |= len(before)!=2 or 'role' not in before or not after['content'].strip()
                    if isinstance(before.get('content'),list):
                        ambiguous |= any(isinstance(p,dict) and len(p)!=2 for p in before['content'])
        if data=={} or data=={'messages':None}:
            label='missing' if data=={} else 'null'
            boundaries[label]=dict(template_arg=proc.template_input,branch=ref,lane=lane)
        rows.append(dict(case=index,reference=ref,lane=lane,ambiguous=ambiguous))
    return dict(rows=rows,functions=lines,fingerprint=PIN,visible=visible,boundaries=boundaries)


def run(out):
    out.mkdir(parents=True,exist_ok=True)
    try:
        doc=asyncio.run(replay(Path(__file__).resolve().parents[1]))
    except Exception as exc:
        import traceback
        traceback.print_exc()
        doc=dict(decision='参照证据不足',blocker=type(exc).__name__,limits=LIMITS,next='核对源码指纹和依赖。')
        (out/'result.json').write_text(json.dumps(doc))
        return
    verify(doc['rows'])
    lines=['# 纯文本队列的输入检查','',LIMITS,'',
           '只接收明确的非空字符串或内容全为字符串的标准消息，允许客户端默认采样参数，未知字段保留在普通队列。'
           '参照取真实函数的分支，在媒体读取前停止。inline 表示进入有序内容分支，未验证资源有效性。'
           '歧义标记额外检查空内容及会被归一化忽略的字段。所有样本使用相同请求标识。','',
           '|编号|输入摘要|真实分支|歧义|队列|','|---:|---|---|---|---|']
    for row,sample in zip(doc['rows'],doc['visible']):
        lines.append(f"|{row['case']}|{sample}|{row['reference']}|{row['ambiguous']}|{row['lane']}|")
    (out/'text_route.md').write_text('\n'.join(lines)+'\n')
    doc.update(decision='按真实源函数分支复核分流。',limits=LIMITS,
               next='核对真实客户端默认参数和路由覆盖，不能将合成用例比例外推生产流量。')
    (out/'result.json').write_text(json.dumps(doc,ensure_ascii=False,indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--out',type=Path,required=True)
    run(parser.parse_args().out)
