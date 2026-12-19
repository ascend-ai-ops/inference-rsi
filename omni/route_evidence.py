"""Expose only typed shapes for the frozen synthetic cases, never request contents."""
from hashlib import sha256
import json

from .text_route import FILES, PIN, corpus, location, reference


# These per-file digests must reconstruct the original pre-experiment aggregate.
EXPECTED=(
    'e9c6e62afcdb37f7e48d469d124b3c7d8c1889f72da61d21a3c0787dce8d1c1b',
    '086bc07f92790a79e94ab54ec5611d8153558b1075525127aa9bf989a6c8601a',
    'ea79d65a69f3f28b97a54cf46263a90d1210480546d4b12f17fa19f12a4148a1',
    'f25eccaf5ca0e6b3aa66660a2b30dddadb7b51d45a63b7a26825fe4e076d0724',
    '02d9fd4a9f93aff422efe3c4fa96c2429d33d4c4a1fff635342b79bc4f1e52ef',
    '6550a4aa095463f9e8e85ea1f063c1e1ea4977660014db4f3d2a1d91dad25ae1',
    'd8cb8888848baafbf847388edd8af35d1a089e1478971f972850d5e95ec898d4',
    'c32d69f8f3b29fbbb3aacfa82af63e200ab30d987b2f562c9a9dae5eaddb9285',
    '88c6d8a8abb391280de0abbf038a5ef1a75727ddef2ebdd3b25d7c99948c79e6',
)
FIELDS=set(('role content type text image_url audio_url video_url input_audio url format data '
            'messages audio_bytes images audios videos image audio video ref_audio audio_config '
            'model output_modalities task stream stop stop_token_ids').split())
ENUMS={'role':{'system','user','assistant'},'task':{'tts'},'output_modalities':{'text'},
       'type':{'text','image_url','audio_url','video_url','input_audio','unknown'}}


def shape(value,key=''):
    if type(value) is dict:
        if not set(value)<=FIELDS:
            raise ValueError('unrecognized fixture field')
        return {k:shape(v,k) for k,v in value.items()}
    if type(value) is list:
        return [shape(part,key) for part in value]
    if type(value) is str:
        if value in ENUMS.get(key,()):
            return value
        return 'str' if value.strip() else 'blank'
    if value is None:
        return None
    if type(value) not in (int,bytes,bool):
        raise ValueError('unexpected fixture object')
    return type(value).__name__


def signature(digests):
    if len(digests)!=len(FILES):
        raise ValueError('incomplete source list')
    return sha256(b''.join(k.encode()+bytes(1)+bytes.fromhex(v) for k,v in zip(FILES,digests))).hexdigest()


def evidence(root,folder):
    doc=json.loads((folder/'result.json').read_text())
    actual=tuple(sha256((location(root)/name).read_bytes()).hexdigest() for name in FILES)
    if actual!=EXPECTED or signature(EXPECTED)!=PIN or doc['fingerprint']!=PIN:
        raise ValueError('source fingerprint mismatch')
    ns,lines=reference(root)
    inputs=list(corpus(ns))
    if lines!=doc['functions'] or len(inputs)!=len(doc['rows']) or doc['visible']!=list(map(repr,inputs)):
        raise ValueError('unexpected synthetic cases')
    rows=[]
    for item,sample in zip(doc['rows'],inputs):
        data,params,metadata=sample
        rows.append([item['case'],shape(data),shape(params),shape(metadata),
                     item['reference'],item['ambiguous'],item['lane']])
    return dict(source_sha256={name:dict(expected=x,recomputed=y,match=x==y)
                              for name,x,y in zip(FILES,EXPECTED,actual)},
                aggregate=signature(actual),functions=lines,
                columns=['case','inputs_shape','params_shape','metadata_shape','source_branch','ambiguous','lane'],
                cases=rows,
                scope='补充原实验核验材料，假设、样本和判定条件未改。九文件逐项摘要按原始文件顺序与文件名重建预先固定的合并摘要。'
                      '复算时逐条核对调度前实参和源码分支。仅展示字段、类型、空白和有限枚举，str代表非空值。'
                      '真实入口捕获后，纯字符串、仅含非空字符串内容的标准角色消息和客户端默认参数允许进入专用队列。'
                      '结构化文字列表仍走普通队列。内联内容在有序渲染入口即截断，不对媒体能否解码作判断。')
