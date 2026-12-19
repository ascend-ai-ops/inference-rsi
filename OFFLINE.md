# Omni 无卡复核

在框架目录执行下列命令。默认只访问 GitHub 上固定的公开资源，无需模型、设备、第三方包或令牌。要禁用网络，在命令中加入 `--no-network`。

```sh
python3 offline.py --out /tmp/omni-review
python3 offline.py --out /tmp/omni-trial --evidence /path/to/trial
python3 -m unittest test_offline
```

## 如何使用结果

- `offline.md` 适用于研究复盘。`offline.json` 包含逐轮结果、源码文件摘要和行号、查询范围、PR 编号、各来源检查状态及下一项实验建议。
- 标准输出是一行 JSON。比较 `id` 检测证据变化，`changed` 仅描述指定输出目录内的两个报告文件是否改写。同一个目录复用时，若证据变化会更新这两个文件。需要保留历史版本时为每轮分配单独目录。
- 上游检查读取 [MiniCPM-o 处理组件](https://github.com/sgl-project/sglang-omni/tree/main/sglang_omni/models/minicpm_o/components) 的两份源码，并在同一仓库检查最多 50 项公开 PR。已知先例有 [默认并发预处理 #2316](https://github.com/sgl-project/sglang-omni/pull/2316) 和 [设备图像预处理 #2487](https://github.com/sgl-project/sglang-omni/pull/2487)。代码标记和标题筛选用于定位人工复核入口，不能单独证明方案等同或首创。网络获取失败时查看 `unknown` 项及 HTTP 状态。网络状态为 `ok` 仅表示本轮指定检查全部返回。
- 父项目可选。存在时读取 tests/omni_gil 下历史试验和 repos/sglang-omni 下源码。单独复制框架时仍分析 omni/candidate.py 与 CPU 本机试验代码。缺少本地原始证据就标记未知。档案中的假设与判断纳入摘要，排除重试时间和运行 ID。

## 如何判断图文共用预处理线程

同一轮从 mixed.raw 读取长文本、短文本与四个图像请求。优先读取同目录 mixed.stages，也兼容 stages.raw。每行事件为主机单调时钟、第二列计数、进程号、线程号、请求 ID、阶段、事件。服务器与客户端需共享同一时钟。没有线程身份时，仅凭客户端耗时不能做这项分析。

按请求 ID 截取四个图像各自的 preprocess_start 和 preprocess_end。在短文本 stage_dispatch 时检查这四个区间是否同时覆盖该时刻，且对应四个不同的进程与线程组合。随后比较短文本 preprocess_start 的进程与线程是否复用了占用中的某一个，以及是否对应最早结束的图像。计算首图结束时间减去文本派发时间，再计算文本开始时间减去首图结束时间。这两段相加应等于文本派发至开始的等待时间。首图提前返回时第一段可能为负。

这些结果可定位主机侧任务等待，不能判定线程当时在执行 CPU 工作还是同步等待，也不能证明 NPU 资源饱和。运行时版本、服务精度与计时协议由独立评分器核查。
