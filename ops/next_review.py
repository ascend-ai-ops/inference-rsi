"""One offline question per verified ops receipt. No execution or reward."""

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
        '是否有同一节点在所有场景和复测窗口中都满足单副本的核卡与 NUMA 要求？',
        '候选放置位置，固定平台、卡型和单副本资源需求。',
        '清单无效、缺少必需的拓扑或无共同放置位置时停止。核卡余量只能给出副本数上界。'),
    'slo': (
        '同机同负载复测时，候选能否让各角色的每个请求都达标？',
        '服务版本，沿用已冻结的各角色时延上限。',
        '任一请求的首字、每令牌或端到端时延超过上限，保留原版。'),
    'regression': (
        '同机交错复测时，候选的各角色时延和吞吐能否维持原版水平？',
        '服务版本，保持 AB 与 BA 轮数相等。',
        '任一角色时延均值或 P95 增加、达标数减少或任一吞吐指标下降，保留原版。'),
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
            if detail == 'warning:unbalanced_order':
                return 'evidence'
        else:
            codes.add(prefix)
    if codes & {'invalid_required_scenarios', 'invalid_policy'}:
        return 'policy'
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
    if 'output_mismatch' in codes:
        return 'output'
    if codes & {'invalid_inventory', 'no_capacity', 'no_common_node', 'missing_numa', 'no_common_numa'}:
        return 'capacity'
    if 'slo' in codes:
        return 'slo'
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
