# 测试服务器接入

测试环境使用 OpenSSH。每个代号对应一台主机，先运行问答向导。仅在已授权的专用实验环境登录。密码由终端交给 OpenSSH，框架不读取、持久化或上传密码。

```sh
python3 servers.py configure
python3 servers.py login kp
python3 servers.py probe
python3 cycle.py --wait 960
python3 servers.py logout kp
```

向导依次询问代号、架构、SSH 目标、端口、认证方式、实验根目录、模板、卡号、服务核与压测核。也可用 `configure x86` 编辑另一台机器。跳板等选项请使用用户的 SSH 别名。配置文件 `.local/servers.json` 只对当前用户开放。ask 使用交互登录建立的本地复用会话，空闲 8 小时后过期，可随时 logout。key 使用 OpenSSH 已配的密钥，后台严格检查已知主机。新增主机首次登录需核实指纹。

## 可用性约定

- await_login 等待用户登录。ssh_unavailable 表示连接失败。无 npu-smi、卡不健康、设备忙、模板缺失等均转入离线任务。
- 首版接入单张可见昇腾卡的 Linux 环境。single 要求只看到一张设备，也可指定这一张的物理编号。多卡映射不明确时跳过。设备需健康、无进程、采样计算利用率为零且 HBM 占用不超 10%。二次检查仍无法排除外部任务同时启动的竞态，使用专属分配的卡。
- 服务核和客户端核使用 taskset 列表，须互不重叠。服务器须有 bash、flock、setsid、timeout、curl、C 编译器、npu-smi、Ascend 工具链及已安装依赖。GPU、通用 CPU 和其他 NPU 镜像需要自行实现环境适配。

## Omni 实机约定

`omni/probe.py` 读取状态，`online.py` 封装和取回资料，`omni/experiment.sh` 在新目录中验证、启动服务、压测和清理。实验根目录应保留原实验的 native-site、ab/py-pgo/bin/python、ab/mode、venv/bin/python、models/MiniCPM-o-4_5、sources 和 gilprobe。模板是 gilprobe 下带 live_switch 接入点的插桩版本，含 sglang_omni、omni_meter.py、mode。auto 尝试 size16E、full14、fusion16。仅使用已审核的本地模型和模板。图像处理器 SHA256 校验见 omni/test_candidate.py。干净克隆可直接运行 CPU 流程，实机模板和模型不随框架分发。

每次新建 gilprobe/rsi-任务号。保留原版 CPU、CPU 查表、逐块 NPU 和合并上传 NPU 四路。先在 15 种几何上核对 90 个图块。再进行 4 路各一次预热和 8 轮交错混跑。使用 4 张新图片、并行长文本和延后 90 ms 的短文本，逐轮比较请求哈希，校验 0 KV 命中、实际调用路径、输出和停止原因。图像计时含主机等待。每台机器独立得出结果。卡型和输入不一致时拒绝认定跨机收益。

在模型服务自己的进程组内清理，运行器不重置设备，不调整外部服务。若连接丢失，重复运行 cycle.py 取回原任务。失败的任务保留在 runs 和 archive，原始日志和编译记录在实验目录。确认问题已修复后修改对应脚本或配置才会生成新任务。不要手动删除待恢复任务的状态。
