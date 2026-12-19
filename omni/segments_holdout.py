"""Predeclared segmented-chat cases. Only the pinned client builds the requests."""


def samples(ns):
    message = ns['Message']
    sampling = ns['SamplingParams']
    generate = ns['GenerateRequest']
    build = ns['build_omni_request'].__func__

    def chat(expectation, content, *history, **options):
        messages = [message(role, body) for role, body in history]
        messages.append(message('user', content))
        request = build(generate(messages=messages, **options))
        return request.inputs, request.params, request.metadata, expectation

    def part(value, **extras):
        return {'text': value, 'type': 'text', **extras}

    def marker(kind):
        return {'type': kind, kind: {'url': 'synthetic-source'}}

    # All reference labels below precede application of either routing rule.
    yield chat('strict', ['山'])
    yield chat('strict', [part('  半径  ')])
    yield chat('strict', ['one', 'two', 'three'])
    yield chat('strict', [part('甲'), part('乙'), part('丙')])
    yield chat('strict', [part('x'), ' + ', part('y'), ' = ?'])
    yield chat('strict', ['\n汉字', part('→'), 'かな\t'], ('system', 'Translate'))
    yield chat('strict', ['next'], ('user', [part('first')]), ('assistant', ['second']))
    yield chat('strict', 'continue', ('system', ['start', part('here')]),
               ('user', 'left'), ('assistant', [part('right')]))
    yield chat('strict', [part('image_url'), 'audio_url', part('video_url')],
               model='synthetic-chat', output_modalities=['text'])

    # Inline parts in the current turn or in history. Media references are inert.
    for kind in ('image_url', 'audio_url', 'video_url'):
        yield chat('media', ['front', marker(kind), part('back')])
        yield chat('media', [part('current')], ('user', [marker(kind), 'previous']),
                   ('assistant', 'done'))
    yield chat('media', ['follow up'], ('user', [marker('image_url')]),
               ('assistant', [part('reply'), marker('audio_url')]))
    for key in ('images', 'audios', 'videos'):
        yield chat('media', ['describe', part('it')], metadata={key: ['synthetic-top']})
    yield chat('media', [part('compare')], metadata={'images': ['left'], 'audios': ['right']})

    # Only text is rendered here, but rendering erases extra fields and empty segments.
    for extra in ({'image_url': {'url': 'synthetic-hidden'}}, {'audio': None},
                  {'details': [marker('video_url')]}, {'lang': 'zh'}):
        yield chat('ambiguous', [part('before'), part('inside', **extra), 'after'])
    yield chat('ambiguous', ['next question'], ('user', [part('earlier', images=['hidden'])]),
               ('assistant', 'answer'))
    yield chat('ambiguous', ['next step'], ('assistant', [part('reply', extra=False)]))
    yield chat('ambiguous', ['ask'], ('tool', [part('tool return')]))
    yield chat('ambiguous', ['again'], ('assistant', '  '))
    for body in ([], [''], ['first', ''], ['\u3000', part('body')],
                 [part('body'), part('\n\t')], ['abc', part(''), 'xyz']):
        yield chat('ambiguous', body)

    # The text segments are valid in isolation. Other client options still matter.
    for options in (dict(max_tokens=4), dict(sampling=sampling(stop=['end'])),
                    dict(sampling=sampling(stop_token_ids=[7])),
                    dict(extra_params={'ref_audio': 'synthetic-option'}),
                    dict(metadata={'images': []}), dict(metadata={'trace': True}),
                    dict(output_modalities=['text', 'audio'])):
        yield chat('ambiguous', [part('guard'), 'options'], **options)

    # These fail in text normalization before tokenization.
    for bad in (None, False, 8, ['nested'], [marker('image_url')], part(None),
                part(['not a string']), {'type': 'text'}):
        yield chat('invalid', ['opening', bad, part('closing')])
    yield chat('invalid', ['last turn'], ('assistant', [part('start'), None]))
    yield chat('invalid', ['final question'], ('user', None))
