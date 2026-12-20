# 异构推理服务 Ops 演进计划

**目标是在给定时延与正确性约束下，知道一组 CPU 和 NPU 能服务多少请求、瓶颈在哪里、升级后能否保住收益。** 团队维护跨引擎的服务描述、资源评估、性能诊断、回归和交付流程。鲲鹏、昇腾和两者的协同都在研究范围内。先在已有业务负载上复现问题，再决定改引擎、运行时、算子还是服务编排。

[RSI 流程](../README.md) · [输入样例](example.json) · [示例 SLO](example_slo.json)

## 产品边界

由团队独立交付和维护服务控制面。采集、服务指标、资源约束、候选复核、证据回放和回退建议都可以在本地运行。引擎、集群与路由通过公开协议和可替换适配器接入。外部商用推理平台只用于经授权的同条件对标，不承担产品运行职责，不要求其账号、私有接口或服务。

## 三个业务问题

| 痛点 | 当前证据 | 技术趋势 | 建设路径 | 如何判断价值 |
|---|---|---|---|---|
| 相同卡数下，性能和资源效率难以向客户解释 | 四并发历史记录中，两台整机的首字时延存在差距。纯图片的收益在混跑中可能伴随短文本退化 | 多模态、长上下文、并发解码共享主机与设备，瓶颈随请求组合移动 | 按请求角色建立时延目标，串起队列、批次、图下发、计算与搬运，再用无插桩服务复测 | 达标请求/s/卡、每千达标请求的卡秒、各角色 P95、请求失败率 |
| 引擎切换后要重做资源配置和性能验证，团队成果难以复用 | 已有 vLLM-Ascend、SGLang、Omni 记录，采集格式、计时终点、机器配置不同 | 服务路由、资源调度和计算执行各自演进 | 团队维护公共协议与适配测试。以自研控制面统一诊断、资源评估和版本回退，在 Ray-Ascend 类社区验证独立组件的价值 | 同一负载无需改评估逻辑就能复用的引擎数、下游实际采用、版本兼容与维护责任 |
| 研究结果难以稳定交付，升级后经常需要重新定位 | GDN 候选两端各有一次输出分歧，八路展开在本机回退，单点的时延数字不足以支持上线 | 模型、框架、固件与资源组合扩大了回归范围 | RSI 复算历史证据并保留反例。优化与评分分开演进，按风险选实验，建立发布前复测与回滚流程 | 从发现到可复现实验的时间、重复实验卡时、错放与误拒、升级回归定位和恢复时间 |

年度目标值在代表性业务负载和服务目标冻结后制定。当前样例阈值用于检查工具行为。真实客户流量、价格和生产故障记录均未接入。

## 从原型到一年

以下时间从本次初验起算。每个阶段以验收证据作为进入下一阶段的依据。

| 阶段 | 交付 | 验收与不能推进的条件 |
|---|---|---|
| 现在 · 本地初验 | 同机 A/B 协议、双机历史基线、分角色的服务评估、四份 CPU/NPU 跟踪、资源上界试算、RSI 复算快照 | 能复算两引擎基线、找出 GDN 分歧、识别 Omni 混跑输入未对齐、挡住无效实机记录。模拟数据不记入性能积分 |
| 第 1 个月 · 实机校准 | 固定模型与依赖版本、卡型、CPU 物理核、NUMA、发压端、缓存、精度、采样、请求摘要及到达顺序。优先补齐同图混跑和原版重复性 | 同机交错复测，分离采集轮与性能轮。明确失败和超时。卡型或环境不同就保留为整机观察。输出分歧先查原版和候选各自重复性 |
| 第 2～3 个月 · 跨引擎复用 | 同一模型和输入清单接入两个引擎，采集器输出相同协议。增加冷启动、稳态、版本变更矩阵。接入只读资源清单 | 同一套时延和输出判据可直接复算。小图、长文本和混跑有独立对照。缓存命中、请求角色、时钟或计时终点不同则分组，不排序 |
| 第 4～6 个月 · 半年验收 | 把自研的采集、诊断、资源评估和回退判定串成一条可独立运行的服务流程。对接 Ray 的资源描述，验证一个独立维护的异构资源检查或诊断组件 | 在留出负载上核对预测与实测达标吞吐，验证至少一次受控升级与回退。以可复现用例、兼容测试和实际下游需求决定社区归属 |
| 第 7～9 个月 · 部署试点 | 在隔离环境接入 Ray Serve、Ray-Ascend 或 KubeRay，支持副本布局建议、容量曲线与版本对照 | 验证资源不足、缓存变化和突发流量。先旁路给建议，再做人工批准的小流量试点。预测误差超出预先约定的容差时退回实测表 |
| 第 10～12 个月 · 持续运营 | 可版本化的优化策略、回归集、灰度条件、回滚和故障复盘。形成独立组件的发布及维护机制 | 用真实升级记录评估发现和恢复时间、达标请求成本、适用模型、复用率和社区采用。未验证场景沿用原策略 |

前瞻研究保留三条路径。资源池化与 KV 传输关注长上下文和多实例，跨框架运行时增强关注重复开销，容量建模关注选型和预算。每条方向先写明预期服务指标、可推翻条件和卡时上限，再进入 RSI 选题。无需等到所有层都完成才能验证底层优化。

## 各层的职责与协作

| 层 | 典型组件 | Ops 需要取得或输出的证据 |
|---|---|---|
| 入口与路由 | 网关、SMG、Istio | 请求角色、到达时刻、目标版本、排队与失败，形成可重放负载 |
| 推理服务管理 | 自研服务控制面、Ray Serve 适配器 | 服务目标、版本、实例、副本、观察窗口和可执行的回滚条件 |
| 分布式资源调度 | Ray Core、Ray-Ascend | Actor 及资源组、核卡需求、跨进程数据路径、放置可行性 |
| 集群和容器管理 | Kubernetes、KubeRay、设备插件 | 节点容量、拓扑、设备分配与隔离、故障恢复 |
| 推理引擎 | vLLM-Ascend、SGLang、SGLang-Omni | 请求到批次、前缀命中、KV 分配、预处理和调度的时间线 |
| 语言和计算框架 | CPython、PyTorch、torch_npu | 主线程下发、同步、对象与张量转换的可复现开销 |
| 图编译与算子 | TorchAir、GE、TileLang、Triton、Ascend C | 图分段、重放、访存与融合的候选，保留原版与精度对照 |
| 设备与通信 | CANN、AscendCL、HCCL、Mooncake | Stream、拷贝、设备执行与通信的时间线，结合独立计数器检查资源争用 |

团队先独立维护服务协议、证据和运行管理。按问题归属与引擎、编译、算子团队联合验证，向社区提供能复现、能否证、能回退的实现。当前只接入了本地档案、标准化请求和静态资源清单，表中的部署、路由和集群组件属于后续对接范围。

## RSI 怎样驱动下一轮

1. **定位问题。** 按业务目标读服务基线，区分 CPU 微测、模拟、历史服务和在线实验。记录候选、对照、来源和负面案例。CPU 与 NPU 的交集只回答时间是否重叠。未覆盖下发的理论下界为 max(0, 下发时长 − 计算核区间并集时长)。
2. **内层改实现。** 复用现有反馈和审核机制。新提案只改变一个变量，在固定预算内验证。审核通过才可登记到 LINKS 和 TRIALS。实机归档先走 online.verify，再按原始评分规则计分。单机微测和时序模拟不产生跨机结论。
3. **外层改评估。** 复算新旧判定，记录错误放行、误拒、不可判定及复算成本，保留独立案例。此次新增无效归档获分、轮次缺失、波次错序三类合成回归，同时保留有效对照。历史数据已参与开发，不能充当盲测集。下一步先冻结评估器，再用新服务窗口做留出验证。
4. **形成待复核清单。** 每次回放重算 feedback.ledger 和实机原始记录，再把有效性、输出、时延及证据缺口转成带停止条件的建议。清单仅供审核，未向模型发送原始请求，未自动执行建议。已否证方向有新证据或新变量才重开。Ops 的保守告警独立于现有积分，不靠调阈值增加奖励。
5. **分开做决策。** 鲲鹏差异化沿用原有四项条件和可比环境。通用优化或昇腾优化单列同机收益、正确性和受影响请求，保留跨机复核。部署前必须另做版本兼容、独立负载、人工审阅与回滚演练。

### 下一轮优先级

- **正确性先行。** 用历史分歧定位首个不同 token。分别比较原版多次启动、候选多次启动，在分歧位置留存 logits 和停止原因，保留精度与采样设置。
- **先做一次同图混跑复测。** 固定 1152×768、7 个图块、4 图同发、1 长文本、1 短文本、短文本延迟 90 ms、前缀零命中。运行既有四路径八轮平衡协议，核心对照只改上传粒度。单独核对图像输出、短文本等待、长文本 TPOT 和每卡达标请求数。设备资源归因另开采集窗口。
- **验证并发是否改善重叠。** 同配置下比较并发 1 与 4 的未覆盖下发，区分首段前、段间、收尾，再做无插桩复测。若未覆盖量变化却未改善服务，回查排队、同步与设备计算，不直接兑现为节省时延。

## 运行和复核

在 inference-rsi 仓库根目录执行。独立克隆可用 Python 3.9+ 和标准库运行样例。完整测试还使用本机 C 编译器和可选 Pillow。

```sh
python3 -m ops evaluate ops/example.json --policy ops/example_slo.json
python3 -m unittest discover
```

样例只有合成数据。ops-waves-v1 每份描述同一环境、同一服务和一个场景，baseline 与 candidate 为两版实现。只传请求、输出的摘要及停止原因。两臂使用同一单调时钟，时间以整数纳秒计，每轮序号从 0 连续，AB 表示原版先行，BA 表示候选先行。每个波次的请求须同时在途，波次间不可交叠。混跑必须包含图、文。新图和重放分别要求独立的图像缓存查找记录，前缀缓存另按请求核查。成对顺序和环境信息依赖提交者提供真实记录。

- 首字取第一段非空文本或首个 token。TPOT 按 (结束 − 首字) / (输出 token 数 − 1) 计算。Omni 计至流式结束，vLLM 历史窗计至最后一个 token。SGLang 历史窗缺少逐请求起点，保留独立基线，避免虚构吞吐。
- 达标请求须同时达到该角色的 TTFT、TPOT 和 E2E 目标。按并发波次首发至最后结束累加时间，排除波次间空闲。每卡达标吞吐为达标请求数除以累计秒数和卡数，零达标时单次卡秒成本留空。当前协议拒绝失败和单 token 样本，线上失败率与持续压测容量需要单独采集。
- P95 使用从小到大第 ceil(0.95 × n) 个样本。任何均值、尾时延、达标数或吞吐向坏变化都会提示复测，未做显著性判断。inspect 只表示可供核查。unmatched、output_mismatch、insufficient、descriptive 和 retest 均不能用于发布，所有输出禁用自动采纳。
- 可选 nodes 清单按平台与卡型精确匹配。提供 NUMA 拓扑时逐域计算可容纳的完整副本数，缺少拓扑时默认只估计节点上界。可设置单卡显存下限，结果未考虑干扰和其他应用峰值，也不预测吞吐。不会向集群提交任务。

已有本地宿主资料时运行下列命令。依赖 research/sglang-kunpeng-arm/tests、research/kunpeng-x86-inference/collected 和 RSI 的 archive/1216-omni。缺失时退出并提示补齐，不能用合成数据替补。

```sh
python3 loop.py status
python3 -m ops replay --follow
python3 cycle.py --no-network
```

单次运行可省略 `--follow`。开启后，已有 cycle.py 与 iterate.py 每次生成状态页时同步复算，遵守 PAUSE 和原互斥锁。执行 `python3 -m ops unfollow` 取消联动并保留数据。没有新增后台调度、自动开机、模型调用或云费用。使用 `--no-network` 运行原流程时仅做本地操作。

本机服务报告 `runs/OPS.md` 指向按内容摘要命名的 JSON。相同数据、代码和规则复用快照。文件包含输入与代码指纹、逐场景指标、告警、反馈及待复核项。摘要校验用于发现漂移，不等于可信签名。原始日志和本地快照均不随仓库发布。

### 跨场景联调和复算

以下命令可在独立克隆中执行，写入的文件只有合成数据和派生结果。

```sh
python3 -m ops demo
mkdir -p runs/ops
python3 -m ops demo --fixture > runs/ops/suite.json
python3 -m ops suite runs/ops/suite.json > runs/ops/review.json
python3 -m ops suite runs/ops/suite.json --verify runs/ops/review.json
```

- `ops-suite-v1` 由来源 `source`、必检场景 `required_scenarios` 和输入列表 `documents` 组成。来源只允许 synthetic 或 recorded，由采集方声明。联调用新图、重放、混跑、纯文本四组，分别检查 Chat 和 Completions 两种流式格式。引擎名是协议样例标签，未在 CI 启动模型。
- 每组可用 `ops-waves-v1` 或 `ops-sse-v1`。流式请求的 input 为 SHA-256，events 保存单调时钟纳秒和单行 SSE data。单个 choice 依次提供非空文本、结束原因、最终 usage 和 [DONE]。输出 token 数从 usage 读取，允许同一块返回多个 token。拒绝工具调用、缺失计数、流中断和逆序时间。原始事件只在本地处理，标识符和元数据也应预先脱敏。
- 一组复核要求同引擎、模型、环境、基线、候选和资源规格。场景无缺失和重复，候选逐请求达标、输出一致、无回退告警且有公共可用节点时，才进入人工复核 `manual_review`。资源按各节点跨场景最小上界列出。其余判为 `hold` 或输入无效。进程成功表示完成计算，调用方仍须检查 state。回退字段只记录一致的原版标识。
- `ops-review-v1` 绑定输入和策略摘要，验证时重新运行完整判定。复算检查数据漂移，不能证明提交者身份。合成结果只检验协议和策略，不能计入实机收益。

### 逐请求核对两个引擎

以下命令生成两组独立的合成流式输入，分别按同一策略复算，再核对每个位置的请求。示例用 Chat 与 Completions 两种格式模拟两个引擎。

```sh
mkdir -p runs/ops
python3 -m ops demo --fixture --engine vllm > runs/ops/chat.json
python3 -m ops demo --fixture --engine sglang > runs/ops/completion.json
python3 -m ops suite runs/ops/chat.json > runs/ops/chat-review.json
python3 -m ops suite runs/ops/completion.json > runs/ops/completion-review.json
python3 -m ops parity runs/ops/chat.json runs/ops/completion.json --left-review runs/ops/chat-review.json --right-review runs/ops/completion-review.json > runs/ops/parity.json
python3 -m ops parity runs/ops/chat.json runs/ops/completion.json --left-review runs/ops/chat-review.json --right-review runs/ops/completion-review.json --verify runs/ops/parity.json
```

- `parity` 用同一份 `--policy` 重新计算两份输入并核验各自的复核记录。两侧必须分别达到 `manual_review`。引擎标签须不同，来源、模型、环境、平台、卡型、核卡数、必检场景和实际场景须一致。版本标识可由各引擎独立命名，原版对原版，候选对候选。采集方应在环境和工作负载标识中冻结模型版本、分词器、精度、采样和输入构造方式。
- 以场景、轮次、AB 或 BA 顺序、版本臂和波次内位置配对。请求 ID 只在各自记录中关联图像事件。按位置检查角色、输入摘要、提示与缓存令牌数、图像摘要、查找数和命中数。纯文本也需要前缀计数。四个版本臂的相对到达时刻取最大跨度，与冻结的纳秒容差比较。不同主机的绝对时刻无需相同。
- 流式记录首字取第一段非空文本，结束取 `[DONE]`，转换器会写入顶层 `"timing": "first_text_to_done"`。自行采集的 `ops-waves-v1` 只有实测符合此口径时才可声明该字段。计至末令牌或终点不明的历史数据单独保留。两侧输入和输出必须使用 64 位十六进制 SHA-256 摘要。
- 场景内有一个位置的条件不一致，整组暂停输出比较。条件一致后核对每个位置的输出摘要、生成令牌数和结束原因。结果 `ops-parity-v1` 绑定两份复核记录，按场景列出比较量、分角色计数、各类差异次数和首个请求差异的位置。轮次与位置从 0 开始。到达时间偏差按位置统计，具体请求的内容与计数差异分臂统计，同一请求可能有多项差异。仅在有差异时给出一项 RSI 复核建议。
- 两个引擎各自的原版和候选都可能给出一致答案，但引擎间的答案不同。运行 `python3 -m unittest ops.test_parity` 可复现。示例中 36 个请求位置、两臂共 72 次比较。全部对齐得到 `matched`，发现差异得到 `hold`，输入或记录复算失败则报错。该判定只覆盖提交的样本，不证明答案正确或采集来源真实，不比较引擎速度，不授予积分或切换流量。

### RSI 复核建议与回退演练

沿用「跨场景联调和复算」中已冻结的首轮输入和判定。

```sh
python3 -m ops plan runs/ops/suite.json --review runs/ops/review.json
python3 -m ops demo --holdout > runs/ops/held.json
python3 -m ops plan runs/ops/suite.json --review runs/ops/review.json --holdout runs/ops/held.json
```

每次先复算已保存的结果。若首轮未通过，按证据、版本、输入、输出、容量和服务指标等问题给出一项待核查问题、一个变量和停止条件。通过的首轮进入 `await_holdout`。再次评估需要同一来源类型、服务、必检场景、角色顺序和轮数，并要求独立样本。两个窗口中所有请求的输入摘要集合不可相交。实现按 SHA-256 摘要核查，样本的真实性、采集顺序和训练集隔离仍由采集方保证。

若独立窗口出现输出分歧或服务退化，`rollback_review` 给出首轮基线供人工复核。样本复用、配置变化或资源不足会阻断演练。两窗口都达标时，只在共同可用的节点上给出保守容量上界，进入 `manual_review`。没有调度器写入、在线切流或实际回滚。建议须经原有 RSI 登记和审核后才能成为实验。

单引擎演练还会核对逐轮 AB 或 BA 顺序、计时口径和每个位置的提示令牌数。复测可以使用新内容，样本重复出现的位置应保持一致。按固定场景顺序分别为输入和图像的首次出现编号，后续重复沿用同一编号。这样可以区分同一波次两次请求同图与隔一轮才再次请求同图。旧资料若两侧都缺少计时或纯文本前缀证据，只能沿用原有单引擎判断，不能据此推断引擎之间等价。

### 双引擎联合复测

先按「逐请求核对两个引擎」生成首轮的两份输入和 `parity.json`。以下示例让两个引擎复测同一批新请求，首轮与留出窗口的引擎顺序一致。

```sh
python3 -m ops demo --holdout --engine vllm > runs/ops/chat-held.json
python3 -m ops demo --holdout --engine sglang > runs/ops/completion-held.json
python3 -m ops rehearse --initial runs/ops/chat.json runs/ops/completion.json --holdout runs/ops/chat-held.json runs/ops/completion-held.json --parity runs/ops/parity.json > runs/ops/rehearsal.json
python3 -m ops rehearse --initial runs/ops/chat.json runs/ops/completion.json --holdout runs/ops/chat-held.json runs/ops/completion-held.json --parity runs/ops/parity.json --verify runs/ops/rehearsal.json
```

1. `rehearse` 使用同一策略重算首轮两份记录，核验已冻结的 `parity` 结果。首轮未对齐或复测来源不同就暂停。交换首轮左右输入、改变策略或改动首轮结论会导致复算失败。
2. 分别重算留出窗口的跨引擎差异，以及每个引擎从首轮到留出的独立演练。两边都满足自身要求，仍可能对相同输入给出不同结果。反过来，两次跨引擎结果一致，也可能是复用了首轮样本，或共同改变了采集条件。
3. 每个位置再对两个引擎、两个窗口、原版和候选共八个相对到达时刻求极差。合成例中左侧首轮比参考时刻早 60 ns，右侧留出晚 60 ns，其余两组都准时。逐对检查均在 100 ns 容差内，联合跨度达到 120 ns，应暂停归因。
4. `ops-rehearsal-v1` 记录输入和判定摘要、各侧状态、差异原因与一项复核建议。只有首轮与留出均对齐、两次独立演练和全局到达检查均通过时，才进入 `manual_review`。其余情况为 `hold` 或输入核验失败。单侧 `rollback_review` 只保留在该引擎下，联合结果不指定回退版本、部署节点或流量操作。两个引擎的资源上界分别复算，不代表能同时部署。

### RSI 多窗口复算与样本去重

沿用双引擎联合复测的首轮、`parity.json` 和第一对留出文件。第二对使用窗口编号 2 生成新输入。省略编号等同于窗口 1。合成编号只用于构造测试数据。

```sh
python3 -m ops demo --holdout --engine vllm --window 2 > runs/ops/chat-held-2.json
python3 -m ops demo --holdout --engine sglang --window 2 > runs/ops/completion-held-2.json
python3 -m ops series --initial runs/ops/chat.json runs/ops/completion.json \
  --parity runs/ops/parity.json \
  --holdout runs/ops/chat-held.json runs/ops/completion-held.json \
  --holdout runs/ops/chat-held-2.json runs/ops/completion-held-2.json > runs/ops/series.json
```

重复以上命令并将最后的输出重定向替换为 `--verify runs/ops/series.json` 可核验保存的结果。首轮策略可设置整数 `min_holdout_windows`，默认和下限均为 2。该数量只用于多窗口复算。修改门槛需重新冻结首轮。

- 每个 `--holdout` 提供一对文件。首轮只复算一次，各窗口独立执行联合复测。按提交顺序记录窗口及其原始输入摘要和演练摘要。受阻、缺测和可解析但无法复测的窗口都会保留，后续通过不能覆盖已有失败。文件不可读或 JSON 无效时直接报错。
- 同一窗口内合并两引擎、两版本和全部场景的输入与图像摘要，各自去重。再检查是否与首轮或任何其他窗口相交。更换请求 ID、变更场景、调整摘要大小写都不能消除冲突。重复样本涉及的全部窗口都会被标记，改变提交顺序不会改变冲突数量。
- `manual_reviews` 是单独演练通过的窗口数。`disjoint_reviews` 只计其中与所有其他窗口及首轮都没有样本冲突的窗口。若样本归属不全则留空，此时 `shared_samples` 只反映可核对的窗口。两个计数都不代表统计独立性。
- 所有窗口通过且样本隔离后，再求各位置跨全部窗口和版本臂的到达时间极差，以及每个引擎的共同设备、NUMA、显存与节点失效后容量。任一项不满足则 `hold`，全部通过仅进入 `manual_review`。原始摘要和设备标识不会逐条写入结果，不跨引擎合并容量，不授予积分或执行回退。
- `--verify` 会发现提交序列被删减、替换、调序或结果被修改。需要在首次提交时发现遗漏，可在采集前登记完整清单。

### 采集前登记复测清单

先用输入清单登记所有留出窗口，冻结首轮策略和跨引擎对照，再开始采集留出结果。这里用三个合成窗口演示。首轮沿用上文的 `chat.json` 和 `completion.json`。

```sh
p=runs/ops
for i in 1 2 3; do
  python3 -m ops demo --holdout --window "$i" --requests > "$p/requests-$i.json"
done
python3 -m ops register --window "$p/requests-1.json" --window "$p/requests-2.json" \
  --window "$p/requests-3.json" > "$p/registered.json"
for arm in chat completion; do
  python3 -m ops suite "$p/$arm.json" --policy "$p/registered.json" > "$p/$arm-frozen.json"
done
python3 -m ops parity "$p/chat.json" "$p/completion.json" --policy "$p/registered.json" \
  --left-review "$p/chat-frozen.json" --right-review "$p/completion-frozen.json" > "$p/anchor.json"

for i in 1 2 3; do
  for e in vllm sglang; do
    python3 -m ops demo --holdout --engine "$e" --window "$i" > "$p/$e-$i.json"
  done
done
python3 -m ops series --initial "$p/chat.json" "$p/completion.json" \
  --policy "$p/registered.json" --parity "$p/anchor.json" \
  --holdout "$p/vllm-1.json" "$p/sglang-1.json" \
  --holdout "$p/vllm-2.json" "$p/sglang-2.json" \
  --holdout "$p/vllm-3.json" "$p/sglang-3.json" > "$p/registered-series.json"
```

- `register --policy` 可指定原始策略。每个 `--window` 读取一份 `ops-requests-v1` 清单。按场景名组织 `scenarios`，每个场景包含 `workload` 和有序的 `waves`。每轮包含 `order` 和按位置排列的 `requests`。每条请求给出 `role`、`input`，图像另需 `image_sha256`。摘要统一转小写。清单只写一份，两引擎和两版本共用。不要把原始请求、响应、实测时刻或命中结果放入清单。
- 登记拒绝跨窗口复用的输入和图片，也拒绝新图场景内重复用图。重放场景内部允许重复。各场景的 AB 和 BA 轮数需相等，窗口数需满足门槛，已有登记不能覆盖。新策略的 `holdout_schedule` 只增加按顺序排列的整窗摘要，首轮 `parity` 绑定该策略。删改策略后原首轮无法通过复算。首次复核和 `--verify` 都要求数量、位置和内容完全相符。未登记的旧策略仍沿用最少窗口数和样本去重规则。
- 试着在首次复核时只提交第 1 和第 3 窗。即使两窗独立通过，整体也会因 `schedule_mismatch` 暂停。`schedule.missing` 给出未匹配的计划序号，`schedule.mismatched` 给出不符合预期的提交位置，此例两者均为 `[2]`。每份记录的 `planned_index` 分别为 1 和 3。无法匹配的记录保留为空序号，原始结果仍参与失败和样本冲突检查。
- 本地保存原清单和首轮冻结记录，交由独立审核方在复测前留存摘要。核验只证明与所提供记录一致，无法证明冻结时间、排除登记之前的选择偏差或识别同一输入的未上报重试。单窗演练不能代替多窗口判定。

### 按采集顺序复核首次尝试和重试

同一组预登记输入可能采集多次。若仅提交成功的一次，输入清单仍会匹配。用 `register --track-attempts` 在首轮冻结前启用逐次核对。以下合成例沿用上节的两份首轮输入和前两份请求清单。示例模拟第 1 窗首次超时，重试正常，第二窗正常。

```sh
p=runs/ops
python3 -m ops register --track-attempts --window "$p/requests-1.json" \
  --window "$p/requests-2.json" > "$p/tracked.json"
for arm in chat completion; do
  python3 -m ops suite "$p/$arm.json" --policy "$p/tracked.json" > "$p/$arm-tracked.json"
done
python3 -m ops parity "$p/chat.json" "$p/completion.json" --policy "$p/tracked.json" \
  --left-review "$p/chat-tracked.json" --right-review "$p/completion-tracked.json" > "$p/reference.json"

record_attempt() {
  python3 -m ops attempt --policy "$p/tracked.json" --parity "$p/reference.json" "$@"
}
record_attempt --begin 1 > "$p/start.json"
record_attempt --previous "$p/start.json" --failed timeout > "$p/timeout.json"
previous="$p/timeout.json"
for i in 1 2; do
  record_attempt --previous "$previous" --begin "$i" > "$p/begin-$i.json"
  for e in vllm sglang; do
    python3 -m ops demo --holdout --engine "$e" --window "$i" > "$p/tracked-$e-$i.json"
  done
  record_attempt --previous "$p/begin-$i.json" \
    --record "$p/tracked-vllm-$i.json" "$p/tracked-sglang-$i.json" > "$p/end-$i.json"
  previous="$p/end-$i.json"
done
python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["checkpoint_sha256"])' \
  "$p/end-2.json" > "$p/checkpoint.txt"
```

实采时在发送请求前保存 `--begin` 产生的新快照。由独立采集方按顺序保留每次更新及最后的 `checkpoint_sha256`，复核时使用独立保存的值。示例在本地分文件演示传递过程。若从待审快照临时提取摘要，就无法发现整段尾部被删除。快照无法证明外部采集的真实性、时间或未登记的尝试。

```sh
python3 -m ops series --initial "$p/chat.json" "$p/completion.json" \
  --policy "$p/tracked.json" --parity "$p/reference.json" \
  --attempts "$p/end-2.json" --checkpoint "$(cat "$p/checkpoint.txt")" \
  --holdout "$p/tracked-vllm-1.json" "$p/tracked-sglang-1.json" \
  --holdout "$p/tracked-vllm-2.json" "$p/tracked-sglang-2.json" > "$p/attempt-review.json"
```

- 首次访问按清单顺序，每次只允许一个待完成的尝试。可回到先前窗口重试。两份文件都在时用 `--record LEFT RIGHT` 绑定原始证据，包括性能超限或复核失败的记录。缺少文件时用 `--failed` 登记 `timeout`、`transport`、`cancelled` 或 `invalid_capture`。待完成、失败、损坏和已触发回退复核的尝试均会阻断整个序列。此例共三次尝试，重试一次，首次超时仍保留，结论为 `hold`。
- 按采集顺序为每次 `--record` 提供一对 `--holdout`，无文件的失败尝试无需占位。遗漏、追加、调序、交换引擎或拼接不同尝试的证据都会导致复算报错。将输出重定向换为 `--verify "$p/attempt-review.json"` 可核验保存的结论。快照只含首轮摘要、窗口号、失败代码、完成侧标记与采集摘要。
- `windows[].attempts` 按窗口保留每次尝试，`index` 为全局次序，`attempt` 为窗内次序。相同窗口只计一份样本。逐次通过后仍要核对输出摘要、令牌数和停止原因。若同一引擎所有请求位置的输入、输出与相对计时观测完全相同，保守标记 `reused_capture` 待复核，改名或整体平移场景时钟无法解除。各次观测均参与全局到达时刻和资源交集复核。未启用逐次登记的策略保持原有语义。

### 单侧超时后复核已完成的引擎

两侧都能提供文件时，沿用 `--record` 保留原始文件对。若只有一侧完成，用 `--failed` 指明另一侧失败的原因，并用 `--completed left FILE` 或 `--completed right FILE` 记录已完成侧。两侧都没有文件时仅用 `--failed`。

下面用上节的合成策略和首轮记录演示一次独立采集。第 1 窗首次仅左侧完成，第二次仅右侧完成。两个结果分别复核，仍缺同一次尝试的完整文件对。

```sh
p=runs/ops
python3 -m ops attempt --policy "$p/tracked.json" --parity "$p/reference.json" \
  --begin 1 > "$p/single-start.json"
python3 -m ops demo --holdout --engine vllm --window 1 > "$p/only-left.json"
python3 -m ops attempt --policy "$p/tracked.json" --parity "$p/reference.json" \
  --previous "$p/single-start.json" --failed timeout --completed left "$p/only-left.json" > "$p/first-side.json"
python3 -m ops attempt --policy "$p/tracked.json" --parity "$p/reference.json" \
  --previous "$p/first-side.json" --begin 1 > "$p/single-retry.json"
python3 -m ops demo --holdout --engine sglang --window 1 > "$p/only-right.json"
python3 -m ops attempt --policy "$p/tracked.json" --parity "$p/reference.json" \
  --previous "$p/single-retry.json" --failed transport --completed right "$p/only-right.json" > "$p/second-side.json"
python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["checkpoint_sha256"])' \
  "$p/second-side.json" > "$p/single-checkpoint.txt"
python3 -m ops series --initial "$p/chat.json" "$p/completion.json" \
  --policy "$p/tracked.json" --parity "$p/reference.json" \
  --attempts "$p/second-side.json" --checkpoint "$(cat "$p/single-checkpoint.txt")" \
  --partial 1 "$p/only-left.json" --partial 2 "$p/only-right.json" > "$p/partial-review.json"
```

- `--partial` 后是从 1 开始的全局尝试序号。按发生顺序列出单侧记录。完整文件对仍按自身出现顺序使用 `--holdout`。遗漏、追加、挪动序号或更换已登记文件都会让核验失败。实采复核使用独立保存的末次摘要。
- 每个 `partial` 记录给出完成侧、缺失侧、失败码和已完成文件的摘要。复核先按预登记窗口检查两臂输入与图像，再核对来源、引擎和本侧首轮。只有证据充分的完成侧才保留局部结论与流式指标。两份文件都在但一侧流式记录截断时，已登记的另一侧仍可复核。错窗的超限记录不能触发该窗口的回退建议。逐请求比较时，64 位十六进制输入和输出摘要忽略大小写，旧格式的普通标签仍区分大小写。原文件摘要仍绑定提交的原始字段。
- 单侧已知输入和图像仍参与冲突检查。独立窗口数 `disjoint_reviews` 留空，缺失侧不会被填补。整体保持 `hold`，即使后续尝试完整通过，也不会清除早先的告警。局部 `rollback_review` 只提示人工排查，不给出全局回退版本。

### 私有仓库验证

维护者可在已同步的 `codex/service-ops-ci` 分支执行下列命令。派发前检查个人私有仓库、用量、暂停标记、远端提交与已有任务。其他克隆可直接运行上面的离线步骤。

```sh
python3 cloud.py --branch codex/service-ops-ci --dispatch
python3 cloud.py --branch codex/service-ops-ci --status
python3 cloud.py --branch codex/service-ops-ci --verify
```

最后一步要求该提交的两项工作流任务均成功。下载的归档只在内存读取，检查运行、提交、架构、测试摘要和合成回放与本机是否一致。CI 不上传本机历史资料，独立克隆将跳过对应测试，x86 还会跳过 ARM 专用指令测试。在 Actions 中查看各自的跳过数。此流程没有实机推理性能结论。

### 从 HTTP 流采集单条请求

已获授权的调用方可向 `ops.capture.capture` 传入带读取超时的标准库 HTTPResponse。调用方在发请求前记录同一单调时钟的起点，输入摘要应涵盖实际输入、采样参数及多模态内容，元数据使用脱敏标识符。采集器自身不指定服务地址，也不发送请求。

```python
from ops.capture import capture

with response:
    row = capture(response, request_id=request_id, role="short",
                  input_sha256=input_sha256, start_ns=start_ns)
```

将返回的 row 直接放入 `ops-waves-v1` 对应波次。采集器支持单 data 行、UTF-8、心跳注释和 HTTP 分块传输，按空行完成事件的时间计时。非 200、错误媒体类型、压缩流、缺少结束帧、矛盾的 usage 或超出限制均中止采集。每行最多 256 KiB，每条响应最多 8 MiB、32768 个事件。测试用本机回环服务切开一个中文字符的字节，检查重新组装后的摘要。实际时延不用于合成回归的判定。

复测还会按场景、版本和请求角色比较输入重复次数的分布，防止以单个输入替代一组独立样本。重放场景可保留等量重复。摘要和重复次数无法证明设备缓存已命中或清空，实机需要独立采集缓存指标。

### 诊断文本停顿与结束帧等待

流式适配器与 HTTP 采集器在读取时统计非空文本事件。每条请求的 `stream_timing` 只保留文本块数 `text_chunks`、相邻文本块最大间隔 `max_gap_ns` 和最后文本到 `[DONE]` 的等待 `done_tail_ns`。角色通知、空增量、心跳和用量帧不计入文本块。带文本的结束事件仍计入。每个块可能含多个令牌，令牌数仍取自最终用量。TTFT、TPOT、E2E 的口径不变。

策略可按角色增加 `stream_limits_ns`。每个受约束角色至少指定 `max_gap`、`done_tail` 中的一项，单位为纳秒，取非负整数，等于上限时达标。手工组装的波次需要保留 `stream_timing` 和文档顶层的 `"timing": "first_text_to_done"`。省略此策略时，沿用现有判定和统计字段。

- 只有一个文本块时，最大间隔为空，结束等待仍可测。若要求检查最大间隔则暂停并提示补采。两个块在同一时刻到达时，实测间隔为 0。缺少所需记录不能触发回退。
- 按角色统计每个请求的最大间隔和结束等待，报告可观测请求数、P95、最大值和超限数。演练通过负载条件复核后，单引擎及联合结果中的 `holdout_stream` 会列出复测两臂的统计。任一已配置指标超限，该请求不计入达标吞吐。原版和候选在同一角色、同一指标上均超限时，先复核基线和传输条件。
- 这些时间包含网络、缓冲和客户端读取的影响。单独的文本块间隔不能证明模型逐令牌时延或设备瓶颈。规范化记录只能校验摘要和首尾时刻是否相容，原始 SSE 输入可重算各段间隔。

以下合成命令将混跑短文本拆成两段。首轮间隔 4 ms，留出复测只把第二轮候选间隔改成 7 ms，末段至结束帧的等待由 6 ms 缩短至 3 ms。两次的首字和结束时刻不变。示例上限只用于测试。

```sh
mkdir -p runs/ops
python3 -c 'import json; p=json.load(open("ops/example_slo.json")); p["stream_limits_ns"]={"short":{"max_gap":5000000,"done_tail":8000000}}; print(json.dumps(p))' > runs/ops/stream-policy.json
python3 -m ops demo --fixture --short-gap-ns 4000000 > runs/ops/smooth.json
python3 -m ops demo --holdout --short-gap-ns 7000000 > runs/ops/pause.json
python3 -m ops suite runs/ops/smooth.json --policy runs/ops/stream-policy.json > runs/ops/smooth-review.json
python3 -m ops plan runs/ops/smooth.json --review runs/ops/smooth-review.json --holdout runs/ops/pause.json --policy runs/ops/stream-policy.json
```

### 独立工作树读取历史证据

当运行代码的 Git 工作树与本机档案分开时，可用 `python3 -m ops replay --primary` 做一次复算。它只从同仓库主工作区读取档案和原始跟踪，取得共享读锁后复算，把 `runs/OPS.md` 和带摘要的快照写到当前工作树。两边任一处暂停、主工作区正在采集、锁或档案不存在时停止。此模式不能与 `--follow` 同时使用。复算器与代码摘要来自当前工作树，新增实验需要相应的复算器才能参与评分。

### 对齐同一波次的到达时间

每轮以各自波次最早请求的起点为零，按相同角色和请求位置比较相对到达时刻。整体平移波次不影响判断。独立复测时合并首轮与留出轮的原版、候选四组时刻，取每个位置的最大值与最小值之差，避免两次小偏差叠加后被放行。

策略顶层字段 `arrival_tolerance_ns` 是预先登记的非负整数，单位为纳秒。省略时要求严格一致。实采前应根据发压端精度冻结容差，不能看到结果后修改。每个场景的 `arrival` 汇总请求位置数、最大时差、超限位置数和容差。超限时暂停复核，由 RSI 提议重放到达时间表。这个检查只用于同机对照和独立复测，历史服务档案沿用采集时的评分口径。

加入相对到达时间检查后，旧版复核结果会因缺少新字段而无法直接复验。保留原文件，使用相同原始输入与策略另存本轮结果，再比较差异。

### 分开核查图像缓存与前缀缓存

新图、重放和图文混跑的复核都需要两类证据。新图要求图像摘要在同一版本的窗口内不重复，且图像查找均未命中。重放要求逐请求全部命中。混跑要求两臂同一请求位置的图像查找与命中数一致。图像层没有计数时暂停复核。不能用共享文本前缀的命中数推断图像命中。

- 每份 `ops-sse-v1` 或 `ops-waves-v1` 在文档顶层以 `image_cache` 列表附上引擎实测的图像缓存事件汇总。每条图像请求对应一项，字段为请求 `id`、版本 `revision`、完整请求摘要 `input`、图像内容摘要 `image_sha256`、图像查找次数 `lookups` 和其中命中次数 `hits`。摘要为 SHA-256 十六进制。多图输入按实际图像顺序计算内容清单摘要。采集方须保证每条记录来自对应引擎。目前没有验证引擎身份或计数器真实性的机制。
- SSE 从 `usage.prompt_tokens_details.cached_tokens` 读取前缀复用数，标准化请求以 `prefix_cache` 对象保存 `prompt_tokens` 和 `cached_tokens`。计数须为非负整数且命中数不超过提示词长度。两臂逐轮逐位置匹配，不能用批次总数替代。新图和混跑要求前缀零命中。重放允许匹配的非零前缀。旧的纯文本样例缺少两臂计数时标记 `unobserved_text`，不能据此认定为冷缓存。
- 复测核对各位置的前缀命中数、图像查找数和命中数，跨窗口复用图像即使更改了提示词也会被拦截。证据不全或条件漂移时，先重新采集，不将差异归因于服务版本。复核结果仅携带汇总和计数分布的摘要。
- `python3 -m ops demo --fixture` 展示合成协议。旧版数据若缺少计数，保留原始文件并重新采集。合成计数不得补入实测档案。既有历史回放和 Omni 评分口径不变。

### 按 NUMA 域复核资源放置

节点可携带 `numa_domains`。以下节点共有 16 核和 1 卡，但有卡的域只有 4 核。需要 8 核和 1 卡同域的副本在该节点可放置 0 个。

```json
{
  "node": "node-a", "platform": "kp", "device": "910B2",
  "free_cores": 16, "free_devices": 1,
  "numa_domains": [
    {"id": 0, "free_cores": 12, "free_devices": 0},
    {"id": 1, "free_cores": 4, "free_devices": 1}
  ]
}
```

- 采集方须使用稳定的节点名和域编号。空闲物理核与卡在域间互斥，按相同平台和卡型统计。域列表须非空，域编号为互不重复的非负整数。各域核数、卡数都须是非负整数，两项合计分别与节点总数一致。
- 声明拓扑后，每个副本的核与卡必须来自同一域。跨场景和独立复测均按节点名和域编号求交，先逐域取完整副本数的最小值，再按节点求和。整体容量相同但可用域改变时，暂停复核。没有共同位置时先核对资源，不根据该窗口推断回退。
- 策略顶层可设置 `"require_numa": true`，此时只有提供完整拓扑的节点才可入选。默认兼容旧清单，仅有节点总量时只提供节点级估算。单份评估的 `scope` 区分 `node`、`numa` 和 `missing_numa`。跨窗口不会把节点总量与已知域混用。
- 这些数字只表示静态上界。只有计数的清单无法证明同一张卡未被重复统计。即使有标识，也不能保证资源已预留或请求实际运行在该域。该检查不调用集群接口。

### 检查空闲设备的重复归属

当采集端能提供稳定的脱敏设备标识时，在节点或每个 NUMA 域填写 `free_device_ids` 列表。每个标识是 64 位十六进制字符串，不区分大小写。在同一组实验和复测中，采集端须为同一张卡提供相同的标识，不得直接使用序列号、总线地址或节点内的卡序号。

- 每条列表长度必须等于对应的 `free_devices`。同一清单内，同一设备只能属于一个节点和一个域。有拓扑的节点若提供标识，须在所有域上完整列出，无空闲卡时使用空数组。节点级列表可省略，提供时须与所有域的并集一致。
- 跨场景和独立复测时，先求同一节点、同一域中空闲设备集合的交集，再按单副本所需卡数整除，并与核数上界取较小值。一个两卡副本需要两张共同空闲的卡。两个窗口各有两张卡、只有一张重合时，上界为零。
- 策略 `"require_device_ids": true` 排除只有计数的节点，可与 `require_numa` 独立组合。默认仍接受全程只有计数的估算。同一位置若在某些窗口缺失逐卡证据，不能用总量替代。单份资源估算的 `device_evidence` 标为 `identified` 或 `counts_only`，复核及留出清单只有获得逐卡证据时才标为 `identified`。
- 合成演练使用虚拟标识。实际标识仅用于本地输入和内存求交，不写入复核结果。此检查不能证明采集端的物理卡映射真实，也无法确认卡已预留或已用于推理。

### 按单卡可用显存筛选设备

策略 `min_device_memory_mib` 是每张卡必须满足的最低可用显存，单位为 MiB，取非负整数。省略或设为 0 时不筛选。正值要求逐卡标识与空闲显存证据，在首轮评估前冻结，留出复测使用同一策略。

- 节点的 `free_device_memory_mib` 是从脱敏设备标识到可用 MiB 数的映射，必须恰好覆盖 `free_device_ids` 列出的所有卡。若只在域内列出设备，节点映射覆盖各域并集。也可逐域提供完整映射，空域使用空对象。节点与各域同时提供时数值须逐卡一致。未知、重复或遗漏的标识、负值和小数不能参与复核。
- 先核对完整设备归属，再在每个清单内剔除显存不足的卡，最后按节点、域和卡求交集。仅当某张卡在所有场景和两次窗口中都达标时，才计入副本上界。单份评估的 `memory_check` 区分未提供证据、显存不足和已完成核查。复核结果只保留策略下限和容量结论，不展示设备标识及逐卡读数。
- 合成例中，双卡副本要求每张卡至少 40960 MiB。一张卡有 61440 MiB，另一张卡有 20480 MiB，总量满足两卡需求，实际可容纳的完整副本上界为 0。单卡副本上界为 1。若复测时两卡的可用显存互换，两个窗口没有共同达标的卡，应先核查资源条件。
- 这项检查依赖采集方提供的静态快照。阈值应覆盖部署所需的权重、KV 缓存、工作区和预留空间。当前未实测这些占用，也未对设备执行预留或分配。

### 指定副本目标和节点失效数

可以在首轮策略中增加 `"target_replicas": 3` 和 `"tolerated_node_failures": 1`，表示即使任意一台节点失效，也要有容纳三个完整副本的资源。副本目标为正整数，默认 1。失效数为非负整数，默认 0。两项都省略时沿用原有判定记录。修改任一值都需要重新生成首轮记录。

1. 先按上述核卡、NUMA 域和单卡显存条件筛选，再对必检场景求交。复测时再对两个窗口的原始清单一起求交。
2. 按节点汇总各域的完整副本数。失去一个节点时扣除该节点的全部容量。移除容量最大的指定数量节点，可得最坏情况下剩余的副本数上界。失效数达到可用节点数时，上界为 0。
3. `replica_capacity` 给出失效前的 `resource_upper_bound` 和失效后的 `surviving_upper_bound`。正常情况下已经不足时记为 `insufficient_replicas`，仅失效后不足时记为 `insufficient_failover`。两种情况均阻断跨场景复核与回退归因。若没有共同资源，优先报告节点、域或设备缺失等具体原因。

单份 `evaluate` 在有清单时展示容量检查，服务指标仍单独判定。用 `suite` 和 `plan` 检查完整结论。演练中的 `scope` 指明容量取自首轮（`initial`）、复测（`holdout`）或两个窗口的共同清单（`joint`）。

合成示例中，三个节点首轮上界为 2、1、2，复测为 1、2、2。两个窗口单独扣除最大节点后均剩 3。共同清单只有 1、1、2，失去最大节点后剩 2，须暂停归因。可运行 `python3 -m unittest ops.test_replica_capacity` 复现。

此处假设节点名能唯一、稳定地对应物理节点。仅有计数时无法排除设备重复归属，需逐卡证据时启用 `require_device_ids`。静态估算未验证机架等关联故障、实例重建、切流时间或故障期间的请求达标率。
