# SwarmX · G1 + vbot + 机械手 三方协作 demo（RDK S100）

> **一句话**：在 RDK S100 上做一个机器人「协调层」——G1 站起出发、板端 BPU 视觉找到物料、
> 机械手抓取、交接给 vbot 运回；DAG 编排器负责并行、依赖、重试与失败安全收尾。
> 三套异构 SDK 收敛在统一语义层后面，换机器人不改编排逻辑。

[AI Native 开发记录](./AI_NATIVE_DEV_LOG.md) · AI 辅助过程、人工决策与实机验证

## 评审速览

| | |
|---|---|
| **解决什么问题** | 三台异构机器人（DDS / 串口 / 各自 SDK）无法直接协同；本项目用一个运行在 S100 上的协调层把它们组织成一次完整任务 |
| **方案一句话** | 语义层固定 + adapter 隔离 SDK 差异 + DAG 编排负责调度与容错；S100 的 BPU 与 LLM 分别承担感知与任务拆解 |
| **凭什么相信** | 全部能力可现场复现：真实 BPU 推理 881ms 检出 5 目标；故障注入两组实测；8 个单测全过 |
| **当前状态** | DAG 协作已通过模拟验证。Vbot ASR 写入、机械手单轮出拳和 S100 BPU 推理已分阶段实测。三机完整任务及 G1 与 Vbot 的实际对话仍待联调。 |

**验收口径（评审可直接执行）**

| 能力 | 命令 | 预期 |
|---|---|---|
| 模拟协作 | `python3 run_demo.py` | 成功，约 11s |
| 故障恢复 | `python3 run_demo.py --fault grasp` | 重试 1 次后成功 |
| 安全收尾 | `python3 run_demo.py --fault grasp:9` | 任务失败 + 三方收尾 |
| 真实感知 | `python3 tools/detect.py /app/res/assets/bus.jpg` | 5 个目标，bus 0.92 |
| 真实 BPU 感知 + 模拟协作 | `python3 run_demo.py --image /app/res/assets/bus.jpg` | 成功，约 10.8s |
| 单元测试 | `python3 -m unittest discover -s tests` | 8/8 OK |

## 1. 问题与价值

三台机器人各有通信方式：G1 走 DDS、vbot 走它自己的 SDK、机械手走串口/CAN。
直接在一个脚本里调三套 API，换设备、换固件就得重写；出错时也没有统一的收尾机制。

SwarmX 把差异压到 `swarmx/agents/*.py` 的 `_real_*` 方法里，对外只暴露语义动作：

| Agent | 语义动作 |
|---|---|
| `g1` | `stand_up` `sit_down` `navigate_to` `arm_pose` `stop` |
| `vbot` | `scan_zone` `go_to` `load_cargo` `return_home` `stop` |
| `hand` | `open` `grasp` `release` `close` |
| `perception` | `detect_object` `verify_handover` |

**价值不在顺利时，在出错时**：抓取失败会自动重试；救不回来则下游全部跳过，
G1 停止运动、vbot 驻停、机械手释放——协作系统不会互相伤害。

## 2. 架构

```
 run_demo.py               入口：参数 / 时间线打印 / 故障注入 / 报告导出
     ├─ planner.py         规则规划 或 LLM 拆步骤（只拆步骤，不下发电机指令）
     ├─ orchestrator.py    DAG 调度：并行 / 依赖 / 重试 / 超时 / 失败传播 / abort
     └─ agents/            统一语义层，mock 与真实双分支
          ├─ g1.py         宇树 G1      ── DDS（unitree_sdk2py）
          ├─ vbot.py       vbot 维他动力 ── 待定（SDK 在手，传输未核实）
          ├─ hand.py       机械手       ── 串口 / CAN / Modbus（待定）
          └─ perception.py S100 视觉    ── BPU 真实推理（已验证）

 swarmx/perception_runtime.py   BPU 推理引擎：NV12 预处理 / DFL 解码 / NMS
 swarmx/llm.py                  OpenAI 兼容规划（纯标准库）
 tools/detect.py                单图检测 CLI（画框保存）
```

三个关键设计决策：

1. **语义层固定**：所有 SDK 细节收敛在 adapter，编排器与机器人品牌无关。
2. **执行权在人不在模型**：LLM 只输出步骤 JSON，动作白名单校验；执行、重试、超时、abort 全在编排器。
3. **失败是一等公民**：每步有状态、重试预算和失败传播规则，任务级 abort 有固定收尾顺序。

## 3. 实测证据（本板，可复现）

### 3.1 协作主链路

```
▶  vbot       scan_zone       [vbot_scan]      ← 并行
▶  g1         stand_up        [g1_stand]       ← 并行
✓  g1         stand_up        [g1_stand]  1.20s
✓  vbot       scan_zone       [vbot_scan] 1.50s  material_a 巡检完成，发现 1 个目标
...
✓  perception verify_handover [verify]      ← G1 与 vbot 都到位才放行
✓  hand       release         [release]
✓  vbot       load_cargo      [vbot_load]
✓  vbot       return_home     [vbot_home]
✓  g1         sit_down        [g1_home]
══ 任务结束：成功，总耗时 11.3s
```

### 3.2 故障注入（两组，实跑）

```
$ python3 run_demo.py --fault grasp
  ↻  重试 grasp：注入故障：grasp 第 1 次调用
  ✓  hand grasp 1.20s 已夹紧（力 0.6）
  ══ 任务结束：成功，总耗时 11.6s

$ python3 run_demo.py --fault grasp:9
  —  跳过 g1 sit_down    [g1_home]
  —  跳过 vbot return_home [vbot_home]
  ⚠  任务失败，已触发安全收尾（停止运动 / 释放夹爪）
  ══ 任务结束：失败，总耗时 4.8s
```

### 3.3 真实 BPU 感知

模型 `yolo11n_detect_nashe_640x640_nv12.hbm`，输入 `bus.jpg`（810×1080）：

```
推理+解码 881ms  检出 5
  bus 0.92 / person 0.89 / person 0.84 / person 0.83 / person 0.44
```

端到端：`detect_object` 0.93s 检出 bus 0.92 → `verify_handover` 发现人形目标复核通过 → 任务成功 10.8s。

### 3.4 单元测试

```
$ python3 -m unittest discover -s tests
Ran 8 tests in 0.6s — OK
```

覆盖：DAG 依赖顺序、并行、重试上限、失败传播、abort 收尾、LLM 步骤解析与回退、任务报告结构。

## 4. S100 模型能力地图

**本项目已接入并实测**（`/opt/hobot/model/s100/basic/`）：

| 类别 | 模型 | 状态 |
|---|---|---|
| 目标检测 | `yolo11n_detect_nashe_640x640_nv12.hbm` | ✅ 已接入，881ms/帧 |
| 交接复核 | 同上（person 检测） | ✅ 已接入 |

**板上现成可用、尚未接入**（同一目录共 20 个 `.hbm`）：

| 类别 | 模型 |
|---|---|
| 检测 | yolo11m / yolo12m / yolov8 / yolov8n_seg / yolov10 / yolov5x / yolov3 / yolov2 / yoloe_11s_seg / yolo11n_pose / fcos |
| 分割 | deeplabv3plus / unet_mobilenet / yolo11n_seg |
| 车道线 | lanenet |
| OCR | PP-OCRv3 det + rec |
| 分类 | mobilenetv2 / resnet18 |

**Model Zoo 2.0.1 样例（代码在板上，权重按需下载）**：

| 类别 | 样例 |
|---|---|
| LLM | gemma4-e2b / minicpm5-2b / oellm |
| 语音 | paraformer ASR / kws 唤醒词 |
| 机器人 | himloco（运动控制） |
| VLA | act / pi0 |
| 视觉算法 | SAM 系列 / bytetrack / hobot_mot / depth_anything_v2 / clip / dinov2 等 |

> 说明：「已接入」指本项目代码里能跑、有实测数字；「现成可用」指板上已装模型文件；
> 「样例」指 model_zoo 里有代码与转换脚本，权重可能需下载。三者不混为一谈。

## 5. 技术深度

### 5.1 BPU 推理链路（不是调个 demo 脚本）

- **输入协议**：NV12 双平面 `Y (1,640,640,1)` + `UV (1,320,320,2)`，letterbox 居中填充
- **三尺度解码**：stride 8/16/32，每尺度 DFL 框分支（int32）+ 类分支（float32）
- **量化参数动态读取**：DFL 分支 per-channel scale（axis=3，64 通道）从 `output_quants` 读取，
  **不写死数值**——换模型不会静默出错
- **解码**：DFL softmax 加权求和 → 四边距离 → 网格中心解码 → sigmoid 取 top-1 → 贪心 NMS → letterbox 反算
- **类名回退**：读 model_zoo 的 80 类表，读不到退化为数字标签，不崩溃

### 5.2 编排器

- DAG 依赖 + 多线程并行（`max_workers` 可配）
- 每一步：状态机、重试预算、指数退避、超时放弃
- 失败传播：上游失败 → 下游标记 skipped；某步重试耗尽 → 任务级 abort
- abort 有固定收尾顺序：先 stop 运动，再释放夹爪

### 5.3 LLM 规划的边界

- `plan_with_llm` 把可用 agent + 动作清单拼进 prompt，要求只输出 JSON
- `parse_steps()` 做字段白名单校验，非法动作直接拒绝
- 规划失败自动回退规则规划；执行权始终在编排器
- 密钥只走环境变量，`config.json` 不落 key（项目要提交）

## 6. 工程化

```
swarmx-demo/
├── run_demo.py              入口
├── config.json              设备 / 感知 / LLM 参数（无密钥）
├── pyproject.toml           打包元数据
├── README.md · LICENSE (MIT) · .gitignore
├── swarmx/
│   ├── protocol.py · agent.py · orchestrator.py · planner.py
│   ├── perception_runtime.py · llm.py
│   └── agents/ g1.py vbot.py hand.py perception.py
├── tools/detect.py
└── tests/test_orchestrator.py
```

- 纯标准库 + numpy/cv2，板端无需额外安装
- `python3 run_demo.py --json out.json` 导出结构化报告，便于评审核对
- git 仓库已初始化（`main` 分支），模型文件与运行产物已 gitignore

## 7. 边界与限制（诚实清单）

- **vbot**：SDK 在手但接口名与传输方式未核实（公开资料只有产品新闻）
- **机械手**：协议未定（Modbus-RTU / CAN / 厂商 SDK），`hand.py` 只固定语义
- **真机**：G1 / vbot / 机械手尚未连接到板；`--real` 需先填 adapter
- **感知**：当前为离线图片路径；实时相机需起 TROS 检测节点改订阅，或替换抓帧逻辑
- **超时语义**：真机模式下超时只放弃等待，不强杀正在执行的 SDK 调用线程
- **mock 耗时**：估算值，不代表真机节拍

## 8. 路线图

1. **vbot SDK 上板 + adapter 填通**（最大不确定项，优先）
2. 相机接入：TROS 检测节点 → 感知改订阅实时流
3. G1 与 vbot 的 DDS 互通联调（同网段 / domain 对齐）
4. 演示视频 + 失败场景录制
