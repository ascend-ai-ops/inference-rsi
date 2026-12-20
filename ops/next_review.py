"""One offline question per verified ops receipt. No execution or reward."""

from .placement import BLOCKERS

# Each question has one variable and a condition that stops the comparison.
_PLANS = {
    'policy': (
        '能否按预先登记的必测场景和各角色时延上限复算？',
        '评估规范版本，沿用登记时的阈值。',
        '必测清单无效、阈值缺失或与登记值不符时停止评分。'),
    'evidence': (
        '补齐对照记录后，每个必测场景能否独立复算？',
        '一次只补一个场景的原始对照记录。',
        '场景缺失、重复、记录无效或 AB 与 BA 轮数不等时停止比较。'),
    'identity': (
        '各场景是否对照了同一环境中的同一对服务版本？',
        '一次只校正一个与登记配置不符的服务字段并复测。',
        '若仍有版本、模型、环境或核卡配置差异，停止跨场景汇总。'),
    'input': (
        '两版按同一清单重放后，每个配对的请求是否一致？',
        '请求清单，固定并发和到达顺序。',
        '任一配对的角色或输入摘要不同，停止比较输出和时延。'),
    'cache': (
        '逐请求核对后，图像缓存状态和前缀复用是否符合已登记的场景？',
        '缓存初态，保持请求、模型和到达时间表一致。',
        '缺少独立计数、图像与请求绑定失败、命中条件不同或留出图像复用时，暂停收益与回退归因。'),
    'arrival_schedule': (
        '固定请求组合后，两臂与独立复测窗口的相对到达时刻是否一致？',
        '请求到达时间表，保持轮次、角色顺序与并发不变。',
        '同一请求位置的相对到达时差超出预先登记的容差时，先复测负载，不归因于服务版本。'),
    'output': (
        '固定输入和采样参数后，输出差异是否只在切换版本时出现？',
        '服务版本，两版各自重复并交错对照。',
        '同版重复或两版之间的输出摘要、令牌数、结束原因任一不一致，保留原版。'),
    'capacity': (
        '跨场景和复测窗口的共同资源能否在指定数量的节点失效后仍容纳目标副本？',
        '候选放置位置，固定平台、卡型、单副本需求、副本目标和失效节点数。',
        '设备重复计数、缺少要求的拓扑或逐卡证据、共同容量或失效后剩余容量上界不足时停止归因。'),
    'stream_evidence': (
        '每个受约束的请求是否有相同计时口径的非空文本块和结束帧记录？',
        '流式采集，固定请求和服务版本。',
        '计时终点不明、缺少记录或要求检查间隔却只观察到一段文本时停止归因。'),
    'stream_control': (
        '固定客户端和分块策略后，原版能否稳定满足文本间隔与末段等待上限？',
        '重复采集原版，保持请求、到达时间和超时配置不变。',
        '原版和候选在同一角色的同一指标上均超限时，先复核基线和传输条件。'),
    'stream_slo': (
        '同一采集条件下，候选是否仍会出现过长的文本块间隔或末段等待？',
        '服务版本，固定客户端、请求、分块策略和时间上限。',
        '候选仍有请求超限时保留原版。客户端观测不能单独定位模型或设备瓶颈。'),
    'slo': (
        '同机同负载复测时，候选能否让各角色的每个请求都达标？',
        '服务版本，沿用已冻结的各角色时延上限。',
        '任一请求的首字、每令牌或端到端时延超过上限，保留原版。'),
    'regression': (
        '同机交错复测时，候选的各角色时延和吞吐能否维持原版水平？',
        '服务版本，保持 AB 与 BA 轮数相等。',
        '任一角色时延均值或 P95 增加、达标数减少或任一吞吐指标下降，保留原版。'),
    'engine_conditions': (
        '两个引擎能否按同一模型、输入清单、缓存条件和到达顺序复测？',
        '优先修正首项不一致的采集条件，保持其他条件不变。',
        '来源、场景、计时终点、资源规格或逐请求证据未对齐时，暂停跨引擎归因。'),
    'engine_output': (
        '同输入在两个引擎间的首处差异，能否在各引擎内部重复复现？',
        '切换推理引擎，固定模型、分词器、精度、采样和请求时间表。',
        '同一引擎重复运行不一致，或输出摘要、令牌数、结束原因仍有差异时暂停等价性判断。'),
    'partial_capture': (
        '缺失侧能否与完成侧在同一次新采集中共同复现该窗口？',
        '复核缺失侧的采集故障，保持输入、版本、到达和缓存条件不变。',
        '保留完成侧的局部告警。单侧记录、跨次拼接或原有失败不能作为完整窗口计数。'),
    'attempt_history': (
        '在保留首次尝试和全部重试后，同一窗口的两引擎能否持续通过复测？',
        '按采集顺序复核同一窗口的每次尝试，保持输入和版本不变。',
        '失败、缺测、复用采集文件或同一位置输出漂移时暂停。不得用后续成功覆盖既有异常。'),
    'series_schedule': (
        '所有复测窗口能否按首轮冻结的清单逐项核对？',
        '按预登记位置核对原始采集记录，保留失败窗口和各自的结果。',
        '有缺失、追加、换序、替换或无法识别的窗口时暂停。不得按复测结果重写原清单。'),
    'series_samples': (
        '所有留出窗口的输入和图像能否同时与首轮及其他留出窗口隔离？',
        '留出样本，冻结引擎、服务版本、策略和请求结构。',
        '任一输入或图像跨窗口重复时，标记所有受影响的窗口，暂停累计独立证据。'),
    'series_evidence': (
        '固定首轮和策略后，能否复算预定数量的完整留出窗口？',
        '逐项补齐缺失记录或核对首个受阻窗口的复测条件。',
        '记录不足、采集无效或任一窗口受阻时保留全部结果，暂停多窗口判定。'),
    'holdout_conditions': (
        '独立样本能否保持首轮的波次顺序、计时口径、提示长度和复用位置？',
        '留出样本，固定各请求位置的负载条件。',
        '重复使用首轮输入，或版本顺序、角色、提示令牌数、计时终点及复用模式变化时暂停归因。'),
    'holdout': (
        '候选能否在未参与调优的新留出集上通过全部场景复核？',
        '服务版本，两版使用同一份新留出集交错复测。',
        '仅有合成数据、复用调优样本或出现任一阻断理由时停止。通过后仍需人工复核。'),
}


def _topic(review):
    reasons = review.get('reasons')
    if not isinstance(reasons, list) or not all(isinstance(r, str) for r in reasons):
        raise ValueError('invalid review reasons')
    if review.get('state') == 'manual_review' and not reasons:
        return 'holdout'
    if review.get('state') != 'hold' or not reasons:
        raise ValueError('inconsistent review state')

    # Global reasons start with their code. Scenario reasons start with the scene.
    codes = set()
    for reason in reasons:
        prefix, _, detail = reason.partition(':')
        if prefix in ('new', 'replay', 'mixed', 'text'):
            codes.add(detail.partition(':')[0])
            if detail.startswith('warning:cache_'):
                codes.add('cache')
            if detail == 'warning:arrival_mismatch':
                codes.add('arrival_mismatch')
            if detail.startswith(('warning:stream_slo:', 'warning:stream_control:')):
                codes.add(detail.split(':')[1])
            if detail == 'warning:unbalanced_order':
                return 'evidence'
        else:
            codes.add(prefix)
    if codes & {'invalid_required_scenarios', 'invalid_policy'}:
        return 'policy'
    if 'stream_evidence' in codes:
        return 'stream_evidence'
    if codes & {'no_evidence', 'invalid_evidence', 'missing_scenario', 'duplicate_scenario'}:
        return 'evidence'
    if 'service_mismatch' in codes:
        return 'identity'
    # A single scenario can have both failures but report only output_mismatch.
    if any(s.get('input_unmatched') for s in review['scenarios'].values()):
        return 'input'
    if 'arrival_mismatch' in codes:
        return 'arrival_schedule'
    if 'cache' in codes:
        return 'cache'
    if 'unmatched' in codes:
        return 'input'
    if 'stream_control' in codes:
        return 'stream_control'
    if 'output_mismatch' in codes:
        return 'output'
    if codes & BLOCKERS:
        return 'capacity'
    for topic in ('stream_slo', 'slo'):
        if topic in codes:
            return topic
    if 'insufficient' in codes:
        return 'evidence'
    if codes & {'warning', 'retest'}:
        return 'regression'
    raise ValueError('unknown review reason')


def propose(receipt):
    """The caller verifies the input/policy binding. Never echo receipt contents."""
    if (not isinstance(receipt, dict) or receipt.get('schema') != 'ops-review-v1'
            or receipt.get('auto_promote') is not False):
        raise ValueError('invalid service review')
    review = receipt.get('review')
    if (not isinstance(review, dict) or review.get('schema') != 'ops-decision-v1'
            or review.get('auto_promote') is not False or not isinstance(review.get('scenarios'), dict)
            or not all(isinstance(s, dict) for s in review['scenarios'].values())):
        raise ValueError('invalid service decision')
    return suggestion(_topic(review))


def suggestion(topic):
    question, variable, stop = _PLANS[topic]
    return dict(topic=topic, question=question, variable=variable, stop=stop, auto_promote=False)
