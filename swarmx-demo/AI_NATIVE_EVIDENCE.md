# 实机与测试日志摘录

这些摘录来自 RDK S100 的项目记录和本次复测。只保留演示语句、模型输出、关节反馈和测试结果。摘录省去了 IP、设备序列号及其他语音内容。

## 1. Vbot ASR 写入与历史机械手出拳

从板端 `audio_text/asr.jsonl` 和 `audio_text/rps_latest.json` 读取。第一行是现场演示语句，第二行是此前批准执行的 CPU 版实机出拳结果。`hand: verified` 表示脚本收到了满足目标的关节回读。

```text
{"type": "asr", "text": "你跟我猜拳吧。", "provider": 1}
{"model": "Qwen2.5-0.5B-Instruct-Q4_K_M", "move": "ROCK", "hand": "verified"}
```

## 2. Qwen3 在 S100 BPU 上选择出拳

复测时查看推理子进程打开的设备文件，再打印模型名和生成结果。这次只跑推理，机械手没有执行动作。

```text
/dev/bpu
Qwen3-0.6B-w8 ROCK
```

## 3. 机械手关节状态复查

使用 DexRobot SDK 执行只读 `query`。以下是静止时的回读，12 个关节的 `err` 均为 `0`。

```text
  joint     angle    vel   cur err
  th_dip     9.81      0     0 0
  th_mcp     2.18      0     0 0
  th_rot    10.17      0     0 0
  ff_spr     3.29      0     1 0
  ff_dip     0.00      0     3 0
  ff_mcp     2.72      0     4 0
  mf_dip     1.63      0     0 0
  mf_mcp     1.09      0     0 0
  rf_dip     2.18      0     9 0
  rf_mcp     1.09      0     0 0
  lf_dip     0.54      0     5 0
  lf_mcp     0.54      0     0 0
```

## 4. Vbot 与 G1 的一轮对话预览

在 S100 上运行 `python3 tools/dialogue/swarmx_dialogue.py preview --model --topic '邀请搭档一起合作'`。这是实际 BPU 生成的台词预览。

```text
{"speaker": "Vbot", "text": "G1，邀请你一起合作吧！", "preview": true}
{"speaker": "G1", "text": "大头，我们合作吧！", "preview": true}
```

## 5. G1 语音接口预检

当前 Wi-Fi 上使用 Unitree SDK 只读查询 G1 音量。返回码表明本次探测仍未连通语音服务，双机实际播报仍待验证。

```text
G1 voice GetVolume failed (Unitree SDK code 3102)
```

## 6. 单元测试

在 S100 的项目目录运行 `python3 -m unittest discover -s tests`。

```text
----------------------------------------------------------------------
Ran 8 tests in 0.613s

OK
```

[返回 AI Native 开发记录](./AI_NATIVE_DEV_LOG.md)
