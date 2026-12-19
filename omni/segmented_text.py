"""Conservative text-list admission. Never change the stage payload."""
from types import SimpleNamespace

from .text_route import text_only


def is_text_piece(value):
    if type(value) is dict:
        if (set(value)!={'type','text'} or type(value['type']) is not str
                or value['type']!='text'):
            return False
        value=value['text']
    return type(value) is str and bool(value.strip())


def eligible(request):
    """Delegate all envelope, role, parameter and metadata checks to the baseline."""
    data=request.inputs
    wrapped=type(data) is dict and set(data)=={'messages'}
    messages=data['messages'] if wrapped else data
    if type(messages) is not list:
        return text_only(request)
    projected=None
    for index,msg in enumerate(messages):
        if type(msg) is not dict:
            return False
        parts=msg.get('content')
        if type(parts) is not list:
            continue
        if not parts or not all(map(is_text_piece,parts)):
            return False
        if projected is None:
            projected=messages.copy()
        # The baseline only needs a nonblank string here. No concatenation,
        # normalization or replacement of the original message is necessary.
        projected[index]=dict(msg,content='x')
    if projected is None:
        return text_only(request)
    return text_only(SimpleNamespace(inputs={'messages':projected} if wrapped else projected,
                                     params=request.params,metadata=request.metadata))
