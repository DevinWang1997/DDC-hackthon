# DDC Hackathon — S100 + DexRobot 灵巧手 + VBOT 机器狗 环境备忘

> 调查时间：2026-12-06。本文件是 Claude Code 的项目上下文，记录了 Mac ↔ RDK S100 ↔ DexRobot 灵巧手的完整链路、凭据、SDK 位置、协议要点和控制注意事项，以及 Mac ↔ VBOT 机器狗的连接方式和行走脚本。README.md 是面向评委的项目介绍和复现说明（应用场景、方案架构、成员贡献、测试结果、复现方法），内容与本文件不同。

## 1. 硬件拓扑

```
Mac (darwin)
 └─ USB2.0 HUB
     ├─ S100（地平线 RDK S100 开发板，USB gadget 模式）
     │    ├─ ADB 接口（Mac 未装 adb）
     │    ├─ USB 网卡 (CDC ECM) → Mac 侧 en8
     │    └─ 板载 USB 口 ── ZLG USBCANFD-100U-mini (USB ID 3068:0009)
     │                            └─ CANFD 总线 ── DexRobot 右手灵巧手
     ├─ USB Serial (CH340, idProduct 0x7523) → /dev/cu.usbserial-1110
     └─ USB Serial (CH341, idProduct 0x0542) → /dev/cu.usbserial-1120
```

- **灵巧手不经过 Mac 的串口**，走 S100 上的 ZLG USB-CANFD 适配器。
- Mac 上那两个 CH340/CH341 串口（`/dev/cu.usbserial-1110`、`/dev/cu.usbserial-1120`）用途待定：可打开、被动监听静默（主问从答式协议）。

## 2. 网络连接（Mac → S100）

| 项 | 值 |
|---|---|
| Mac 侧接口 | `en8`，IP `192.168.128.100/24` |
| S100 IP | **`192.168.128.10`**（MAC `02:53:31:30:30:10`） |
| SSH | `ssh root@192.168.128.10`，**密码 `root`**（未配公钥，仅密码认证） |
| 其他开放端口 | 仅 22；常见机器人端口（29999/8888 等）均未开放 |
| ADB | 设备有 ADB 接口，但 Mac 未装 adb（需要时 `brew install --cask android-platform-tools`） |

免密登录尚未配置（可 `ssh-copy-id root@192.168.128.10`）。两种免交互办法：

- `/tmp/ssh_run.exp "<remote cmd>"`（副本在项目 `tools/ssh_run.exp`）— expect 自动输密码，执行一条命令
- **SSH 连接复用**（推荐，不改板子）：先运行 `/tmp/s100_master.exp`（副本 `tools/s100_master.exp`，用 expect 输一次密码并建立复用连接，空闲 1 小时后自动退出），之后直接用普通 ssh/scp：
  ```bash
  ssh -o ControlPath=/tmp/s100.sock root@192.168.128.10 '<cmd>'
  scp -o ControlPath=/tmp/s100.sock <file> root@192.168.128.10:<path>
  ```
  用完可 `ssh -O exit -o ControlPath=/tmp/s100.sock root@192.168.128.10` 关闭。
- USB 网络链路偶尔会断：Mac 上 `en8` 变成 inactive、ping 不通，但板子本身并没有重启。重新插拔 Mac 与 S100 之间的 USB 线即可恢复，Mac 侧的 IP 会自动回来。
- 2026-12-06 下午 USB 链路断开过（Mac 上 `en8` 消失，也找不到 S100 的 USB 设备），之后 S100 改由 Wi-Fi 访问：`ssh root@10.20.40.49`，密码仍是 `root`（地址由路由器分配，可能变化；SSH 标识与 USB 方式相同）。`tools/s100_master.exp` 和 `tools/ssh_run.exp` 里写的是 USB 地址，用 Wi-Fi 时要先把脚本里的地址（以及 socket 路径）换成当时的 IP 再运行

## 3. S100 板卡信息

- 地平线 **RDK S100**，hostname `ubuntu`，Ubuntu 22.04（OpenSSH 8.9p1），内核 `6.1.158-rt58-DR-4.0.5`
- Python **3.10.12**（系统自带），已装 numpy 1.26.4、PyYAML 5.4.1
- `/opt/tros/humble` — TogetheROS.Bot（ROS 2 Humble），含 hobot_* 系列包（hobot_llamacpp、hobot_tts、hobot_usb_cam、hand_landmarks_mediapipe 等）
- `/root/rdk_model_zoo` — 模型仓库
- **ZLG CANFD 走用户态库 `libusbcanfd.so`，没有内核 can0 接口**（`ip link` 看不到 can，candump/cansend 用不了，虽然装了 can-utils）
- **板子系统时间不准**（显示 2025-08-27），不要用板上文件的时间戳判断先后；板上没有 curl

## 4. 灵巧手 SDK 与控制程序（都在 S100 上）

### 4.1 Python SDK
- 路径：`/opt/dexrobot/pyzlg_dexhand-0.1.3/`
- **未安装进 Python path**，直接用需：
  ```bash
  PYTHONPATH=/opt/dexrobot/pyzlg_dexhand-0.1.3 python3 your_script.py
  ```
- 结构：`pyzlg_dexhand/`（`dexhand_interface.py`、`zcan.py`、`zcan_wrapper.py`、`dexhand_protocol/`）+ `driver/libusbcanfd.so`
- 固件版本：6 块板卡均为 `0x6597`
- Mac 项目目录 `sdk/` 是这份 SDK 源码的只读副本（不含 driver），方便本地阅读

### 4.2 控制脚本 `dexhand_gesture.py`（★ 已在硬件上验证可用）
- 源码在 Mac 项目目录的 `robo_hand/dexhand_gesture.py`；板上副本在 `/opt/dexrobot/pyzlg_dexhand-0.1.3/`（改动后用 scp 覆盖过去）。脚本优先从板上的这个固定路径加载 SDK（也可以用环境变量 `DEXHAND_SDK` 指定），所以放在板子的任何目录下都能运行
- 自带适配 100U-mini 的 `MiniCAN` 类、带反馈校验和安全保护的 `Hand.move()`，以及剪刀石头布手势
- 用法（在板上）：
  ```bash
  cd /opt/dexrobot/pyzlg_dexhand-0.1.3
  python3 dexhand_gesture.py query                 # 只读：打印 12 个关节角度
  python3 dexhand_gesture.py clear                 # 清除电机堵转保护错误
  python3 dexhand_gesture.py goto --joint lf_dip --deg 30   # 单关节走到绝对角度
  python3 dexhand_gesture.py flex --joint lf_dip --deg 10   # 单关节弯 10° 再回原位
  python3 dexhand_gesture.py rps                   # 石头 → 剪刀 → 布 → 张开手
  python3 dexhand_gesture.py rps --rounds 5 --random       # 随机出 5 次
  python3 dexhand_gesture.py pose rock             # 保持某个手势（见下面的手势定义）
  ```
- 手势定义（"收拢"的拇指停在 30°）：
  - 石头 `rock`：四指握拢 + 拇指收拢
  - 剪刀 `scissors`：食指中指伸直、无名指小指握拢 + 拇指收拢
  - 布 `paper`：五指伸直
  - 手枪 `pistol`：食指伸直，中指无名指小指握拢，拇指伸直
  - 点赞 `thumbs_up`：四指握拢 + 拇指伸直
  - 耶 `peace`：和剪刀是同一个姿态（食指和中指张不开，见 5.2 第 4 条的 `ff_spr`）
  - 中指 `middle_finger`：中指伸直，食指无名指小指握拢，拇指收拢
- 实测：标准一轮和 16 次随机出拳（覆盖所有手势间切换）全部到位；每个手势不到 1 秒到位，保持 1.8 秒
- 动作序列脚本 `dexhand_gesture_series.py`（2026-12-06 写好；源码和板上副本与上面两个脚本在同一目录）：按固定顺序做手势，每个保持 5 秒，结束后张开手。顺序和保持时间改脚本里的 `SERIES` 和 `HOLD`。2026-12-06 板子重启后在真手上实测：六个手势全部到位、无报错，结束时张开手，其中"手枪 → 中指"的切换也正常
  ```bash
  python3 dexhand_gesture_series.py            # 点赞 → 布 → 剪刀 → 石头 → 手枪 → 中指，每个 5 秒，然后张开手
  python3 dexhand_gesture_series.py --hold 3   # 每个手势保持 3 秒
  ```

### 4.3 抓取脚本 `dexhand_grasp.py`（已在硬件上验证：握住并夹紧纸杯）
- 源码在 Mac 项目目录的 `robo_hand/dexhand_grasp.py`；板上副本与 4.2 相同。两个脚本必须放在同一目录（抓取脚本依赖 `dexhand_gesture.py`）
- 原理：每个关节每次只前进 4°。关节停住、到不了目标，或指尖触觉超过 `--force`（默认 1 N）时，判定为碰到了物体，停在接触点并只多给 `--squeeze`（默认 1°）的夹持量。保持期间持续监控，指尖力超过限值就一度一度地松开
- 用法（在板上）：
  ```bash
  python3 dexhand_grasp.py grasp               # 四指、然后拇指，闭合到物体上并保持 20 秒
  python3 dexhand_grasp.py grasp --no-thumb    # 只闭合四指
  python3 dexhand_grasp.py grasp --force 6     # 触觉上限 6 N：闭合到被物体挡住为止，得到夹紧的握持
  python3 dexhand_grasp.py hold --seconds 600  # 继续保持并监控
  python3 dexhand_grasp.py status              # 报告当前握持，不改变姿态
  python3 dexhand_grasp.py release             # 张开手放开
  ```
- 手里握着东西时**不要运行 `dexhand_gesture.py` 的 `query` / `pose` / `rps`**：它们的反馈请求会让电机松手。查看状态用 `status`
- 2026-12-06 握纸杯的实测结果，有两档：
  - **围住**（默认触觉上限 1 N）：四指的根部关节在 52–58° 被纸杯挡住，指尖停在 12–50°，拇指在 16° / 20° 处停住；指尖触觉力均为 0，纸杯被围在手里但没有被夹紧。
  - **夹紧**（触觉上限 6 N）：手指闭合到被纸杯挡住（食指 58°、中指 56°、无名指 63°、小指 62°，指尖 14–47°），拇指 8° / 14°。纸杯被夹在手指与拇指尖之间，拇指尖触觉稳定在约 4.8 N，20 秒内角度和力都没有变化。
- 抓取逻辑先在模拟手上测试，Mac 本地即可运行、不需要硬件：`python3 tools/simulate_grasp.py`

### 4.4 C 测试程序（已编译；.c 源码在 Mac 项目 `ref/c_test_programs/`）
- 路径：`/tmp/ddc-dexhand.U5yT4G/`（含 `libusbcanfd.so`、`zcan.h`、部署包 `pyzlg-deploy.tar.gz`）
- ⚠️ **/tmp 重启会被清空**，重启后需重新部署（解开 `pyzlg-deploy.tar.gz`，或先把该目录备份到 /home）
- 运行方式：
  ```bash
  cd /tmp/ddc-dexhand.U5yT4G && LD_LIBRARY_PATH=. ./query_pose <board_id>
  ```

| 程序 | 功能 | 备注 |
|---|---|---|
| `query_pose <7-12>` | 查询指定板卡手指位姿（只读，安全） | 右手板卡 ID 为 7–12 |
| `read_firmware` | 读固件版本（只读，安全） | |
| `read_right_board` | 读右手板卡信息（只读） | |
| `listen_dexhand` | 监听 CANFD 流量（只读） | |
| `move_middle_once` / `move_middle_15deg` / `move_middle_direct` | 中指运动 | **会动！** |
| `finger_wave_once/full/three/resume` | 挥指演示 | **会动！** |

### 4.5 已验证 / 未验证
- ✅ 6 块板卡在线、均回反馈；固件版本可读
- ✅ 四指的 MCP、DIP 和拇指的 `th_mcp`、`th_dip`、张开关节 `ff_spr` 均可按角度准确控制
- ✅ 剪刀石头布完整流程
- ✅ 手枪手势 `pose pistol`（2026-12-06 实测）：布 → 手枪、石头 → 手枪 → 布都到位、无报错；到位时食指 2–4°，中指、无名指、小指 70–73°，拇指 1–2°
- ✅ 点赞 `thumbs_up`、中指 `middle_finger`、耶 `peace`（2026-12-06 实测）：布 → 点赞 → 石头 → 点赞 → 中指 → 石头 → 中指 → 耶 → 布全部到位、无报错；点赞时拇指 1°/1°，中指手势时拇指 29°/29°、中指 0–1°
- ⏸ OK 手势（拇指尖和食指尖捏在一起）没有实现，原因和已查明的角度见 5.2 第 16、17 条
- ✅ 动作序列脚本 `dexhand_gesture_series.py`（2026-12-06 实测）：点赞 → 布 → 剪刀 → 石头 → 手枪 → 中指，每个保持 5 秒，全部到位、无报错，结束时张开手
- ⚠️ 2026-12-06 一次让拇指顶住食指的测试之后，拇指根关节 `th_mcp` 一度行为异常（见 5.2 第 18 条）；板子断电重启后恢复正常，原因没有查清。不要再做让拇指顶向手指的测试
- ✅ 步进闭合握住纸杯（围住，夹持力很小）
- ⏸ `th_rot`（拇指旋转）从未动过
- ⏸ SDK 的 `PROTECT_HALL_POSITION` 等其他控制模式未试；`IMPEDANCE_GRASP` 只在食指上试过空载和小角度（见 5.2 第 9 条）

## 5. CANFD 协议与控制注意事项

### 5.1 协议要点（从 SDK 和 C 源码整理）
- 适配器：ZLG USBCANFD-100U-mini，`VCI_OpenDevice(type=43, index=0)`，单通道
- 波特率：1M/5M —— `clk=60MHz`，仲裁段 `tseg1=14, tseg2=3, sjw=3, brp=2`；数据段 `tseg1=1, tseg2=0, sjw=0, brp=2`
- 关节顺序（12 个电机）：`th_dip, th_mcp, th_rot, ff_spr, ff_dip, ff_mcp, mf_dip, mf_mcp, rf_dip, rf_mcp, lf_dip, lf_mcp`；每块板卡 2 个电机，板卡 0 = 拇指，2–5 = 食指/中指/无名指/小指（电机 1 = DIP，电机 2 = MCP）
- **单板指令帧**：ID `0x100 + 7 + 板卡号`（即 0x107–0x10C），12 字节：`[0]=0x44`（CASCADED_PID）、`[1]=`电机使能位、`[2:4]=`电机 1 目标、`[4:6]=`电机 2 目标、`[6:8]`/`[8:10]=`速度、`[10]`/`[11]=`电流。目标 = 角度° × 100
- **反馈帧**：ID `0x180 + 板卡 ID`（0x187–0x18C），64 字节：`[12:14]`/`[14:16]` = 电机 1/2 角度（0.01°），`[46]`/`[47]` = 电机 1/2 错误码
- **清除错误**：向每块板发 ID `0x100 + 7 + 板卡号`、数据 `03 A4`，板卡在 `0x80 + 板卡 ID` 上回 `03 A4 00 01`
- 同一时刻**只有一个进程能占用 ZLG 适配器**

### 5.2 控制注意事项（实测得出，很重要）
1. **运动必须用单板指令帧**。SDK 默认的 64 字节广播运动帧在这只手上不会让任何电机动（板卡只回反馈）。
2. **电机运动过程中绝不能发"不选中任何电机"的广播帧**（即 SDK 的反馈请求、`send_broadcast_command(enable_motors=[False]*12)`、`reset` 类调用）。否则正在运动的电机会脱离位置闭环，沿当前方向一直转到机械止点（测试时因此把环指 MCP 顶到过两端止点，触发了保护，未发现损坏）。要看运动中的反馈，应**重发同一条单板指令**并读取它的应答。
3. **错误码 4 实际是堵转保护**（SDK 里叫 `PARAM_ERROR`，名字有误导性）。规则（实测）：给电机一个**新目标**后，如果它停住不动、且离目标超过约 1.5°，持续 200 ms（板卡配置的 `stall time`）就会被断电——**误差只有 2–4° 也会触发**。手指碰到物体、顶到止点、拇指压到握拢的手指都会触发。触发后该板卡对单板指令**停止应答**，需按 5.1 清除错误后才恢复；**在其它关节运动途中清除错误是安全的**（已实测）。
4. 关节行程（实测）：

   | 关节 | 范围 | 备注 |
   |---|---|---|
   | 四指 MCP | 0°（伸直止点）– 约 77° | 72° 可安全到达 |
   | 四指 DIP | 0° – 约 75° | 目标 90° 会停在 74.7°，不报错 |
   | `th_mcp` / `th_dip` | 实测到 35°（README 标称 th_mcp 0–90°） | 四指握拢时约 35° 就压到手指并触发保护；30° 安全 |
   | `ff_spr`（手指张开） | 实测到约 19° | 会带动食指 MCP（3°→11°），还可能堵转；不建议用在手势里 |
   | `th_rot` | 未知 | 静止读数约 7.5° |

5. 板上旧的 `control_right_hand.py --move-once` 和 `finger_wave_demo.py` 在下发运动后用广播帧轮询反馈，有第 2 条的隐患，**不要再运行**；单关节测试用 `dexhand_gesture.py goto/flex`。
6. 离目标不到约 3° 的小修正，电机可能因摩擦停在与目标差几度的位置，到位判断容差取 4°。
7. 速度参数 2000 与 5000 观感差别不大，关节走完全行程约 0.4–0.7 秒。小步长时关节本来就动得慢（下 4° 的目标时约 0.1–0.25 秒才到位），不能用速度来判断是否遇到了阻力。
8. **位置模式下手指无法持续用力**：顶着物体时只要误差超过约 1.5° 就会被断电，所以抓取时夹持量只能给 1° 左右，得到的是"围住"而不是"夹紧"。
9. **阻抗抓取模式**（`ControlMode.IMPEDANCE_GRASP`，指令首字节 `0x77`）很"软"：下 4° 的目标，指根关节只动约 2°，速度也慢，电机电流只有个位数到几十。关节被物体顶住、误差增大时，它**同样会触发堵转保护**（2026-12-06 把目标推向握拳角度时，7 秒内触发了 14 次）。不能用它来加大握力。
10. **指尖触觉**：反馈帧 `[16:20]` 是法向力（牛，float32），五个指尖各一个，没接触时为 0。只有指尖有传感器，手指其它部位的接触读不到力。
11. **抓取逻辑的已知限制**：如果物体被压扁的速度和关节闭合速度差不多，而且接触点不在指尖，脚本识别不出来；小步长和触觉限力是仅有的保护。
12. **握持只有"围住"和"夹紧"两档**：手指停在接触位置时，纸杯被夹在手指与拇指尖之间；各关节退开几度后夹持就消失了（触觉降到 0）。在位置模式下"多给 1°"并不代表小力，在这个夹持几何下对应数牛。
13. **指尖超限时，要让所有搭在物体上的关节一起退让**，因为物体可能是被别的手指压到这个指尖上的；只退感觉到力的那个手指没有用。退不动的关节要停止让它退让，否则它的板卡会反复触发保护。
14. `dexhand_grasp.py tighten`（用阻抗抓取模式加力）只在模拟手上测过。
15. **默认设置下这只手压不烂纸杯**（2026-12-06 实测）。原因是握力被堵转保护限制在两个够不着的区间：
    - 稳态：误差超过约 1.5° 就会被断电，所以持续握力上限就是"多给 1°"的水平（夹纸杯时拇指尖约 5 N）。
    - 动态：电机的力要 0.3–0.5 秒才建立得起来，而关节被顶住 0.2 秒就会被断电。每 0.13 秒推一下、再松 0.1 秒的脉冲式挤压，电流峰值只有约 28，拇指尖仍是约 5 N。
    要更大的力，只能改动出厂设置（调长堵转保护时间，或提高指令中的电流上限），这两项都没有尝试过。
16. **拇指的两个关节要一个一个动**（2026-12-06 实测）：给 `th_mcp`、`th_dip` 同时按小步（1–2°）加目标时，两个关节并不同步跟随——一次只有根部在动、另一次只有指尖在动，读数还会来回跳。先把一个关节定住、再逐步动另一个，读数才稳定。只弯拇指根到 21°，或只弯拇指尖到 30°，拇指尖的位置完全不同。
17. **拇指碰到手指时，触觉传感器读不到**（2026-12-06 实测）：食指弯到 45°/72° 时，拇指在 8°/17° 或 18°/12°（拇指根/拇指尖）会顶到食指，此时两边的指尖触觉都是 0，但食指已被顶偏 2–3°。所以不能靠触觉判断拇指是否碰到了手指，要看被顶的那根手指的角度有没有偏离目标。一步 1° 就足以把对方顶到触发保护，检查必须在每一步的运动过程中进行，等一步走完再检查来不及。另外：食指只弯到 25°/72° 时，拇指根到 20°、拇指尖到 30° 都还够不到食指。
18. **拇指顶住食指的后果**（2026-12-06）：为了做 OK 手势，让拇指去顶弯着的食指，出了两次意外。两次都触发了食指板卡的堵转保护，同时各有一块没有参与的手指板卡也被触发（一次无名指，一次小指），原因不明。清除错误后第二次出现下面的异常：拇指根关节 `th_mcp` 停在 7.6°（正常约 1–2°），给它 1° 的目标时电机完全不动作（电流为 0，也不报错），给它 15° 的目标时电机在转（速度约 7000，电流 6–10），角度反而降到 4.9°。原因不明：可能是板卡状态要断电才能复位，也可能是拇指根部在顶撞中受损。**查清之前不要再让拇指顶向手指**，也不要做 OK 手势。
    板子断电重启之后，`th_mcp` 恢复正常：能回到 1°，也能到 30°，随后整套动作序列在真手上运行正常。异常的原因仍然没有查清。

## 6. Mac 本机环境备注

- 当前 shell 的 `python3` = `/Users/qimingwang/Documents/Moon-Hackthon/.venv`（Python 3.11.15，uv 管理），已装 `pyserial 3.5`；系统 `/usr/bin/python3`（Xcode）也有 pyserial
- 本项目目录 `~/Documents/DDC-hackthon/`：`robo_hand/`（两个程序：`dexhand_gesture.py` 手势控制、`dexhand_grasp.py` 抓取）、`robo_dog/`（`g1_walk.py` 宇树 G1 行走、`vbot_walk.py` 机器狗行走、`dexhand_mcp.py` 狗和灵巧手的桥接服务、`dexhand_hi.py` 灵巧手打招呼程序、`s100/`（S100 上生成回答和决定出拳的程序：`bpu_brain.py` 用 BPU 上的 Qwen3-0.6B，`internvl_brain.cpp` 及其编译脚本用 CPU 上的 InternVL3.5-1B，现在没有使用）、`start_dexhand_mcp.sh` 桥接服务的启动脚本、`init.sh` 狗的开机入口、`device-AGENTS.md` 给狗的长期指令）、`sdk/`（SDK 源码副本）、`ref/c_test_programs/`（C 测试程序源码副本）、`tools/`（S100 和机器狗的 expect 脚本、抓取逻辑的模拟测试 `simulate_grasp.py`、行走方向修正的模拟测试 `simulate_walk.py`）、`robot_g1/`（G1 的动作和互动程序：`g1_actions.py`、`g1_interact.py`、公共部分 `g1_common.py`、不接硬件的测试 `test_with_fake.py` 和说明 `readme.md`）、`hand_files/`（灵巧手指标的问答记录、指尖触觉测试的数据和说明）、`swarmx-demo/`（多机器人协作编排层，是独立的子项目，有自己的 `README.md`）

## 7. 板上无关旧项目（别误动）

- `/home/sunrise/s100-coordination/` — 8 月 DDC 的「Vbot/G1 巡检接力」网页协调控制台（`python3 app.py` → `http://127.0.0.1:8765`，可 SSH 端口转发到 Mac），与灵巧手无关
- `/home/sunrise/ddc-coordination-v1/` — 同上旧版

## 8. 建议下一步

1. 演示前先跑 `python3 dexhand_gesture.py rps` 确认手感；如需调整手势角度，改脚本里的 `FIST` / `THUMB` / `GESTURES`
2. 若要做"人机对战"：S100 上已有 `hand_landmarks_mediapipe`，可用摄像头识别人的手势，再用 `dexhand_gesture.py` 里的 `Hand.move()` / `targets_for()` 让灵巧手出对应的输赢手势
3. 备份 `/tmp/ddc-dexhand.U5yT4G/` 到 `/home/sunrise/`（防重启丢失）
4. 需要比"夹紧"更大的握力时：在默认设置下做不到（见 5.2 第 15 条）。可行但未经尝试、有硬件风险的途径是临时调长板卡的堵转保护时间（`set_stall_time`，不保存到 flash，断电或改回即恢复）或提高指令中的电流上限（默认 20；SDK 允许输入到 599，但指令里每个电流只占 1 个字节，实际最多设到 255，再大会被发成错误的值）
5. 可选：配置 SSH 免密、安装 adb、给板子校时

## 9. VBOT 机器狗（VitaDynamics 大头，DEV 极客版）

入门教程：<https://forum.vbot.cn/t/agent/159>（WebFetch 被拦截，用 `curl https://forum.vbot.cn/t/agent/159.json` 可以取到）。

### 9.1 连接（Mac → 机器狗）

| 项 | 值 |
|---|---|
| 方式 | 无线，用 Vbot App 配网；Mac 和狗在同一局域网 |
| 狗的 IP | **`10.20.40.42`**（2026-12-06 的值，由路由器分配，重启或重连后可能变化，以 App「设置 → 关于」里显示的为准） |
| SSH | `ssh vbot@10.20.40.42`，**密码 `vbot`** |
| 有线固定地址 | `192.168.126.2`（需要 USB-C 转网口；Mac 侧网卡设为 `192.168.126.100/24`，网关和 DNS 留空，不要设成 `192.168.126.2`） |
| 免交互办法 | 运行 `tools/vbot_master.exp [ip]` 建立连接复用（用 expect 输一次密码），之后 `ssh -o ControlPath=/tmp/vbot.sock vbot@10.20.40.42 '<cmd>'`，`scp -o ControlPath=/tmp/vbot.sock ...` |

### 9.2 实机信息（2026-12-06 核对）

- Ubuntu 22.04.5，aarch64，Python 3.10.12，hostname `ubuntu`，用户目录 `/userdata/vbot`
- 应用版本 **V1.6.0-17**（`aorta topic echo /ota_version --count 1`），在 vbot-lab 仓库的适配范围（V1.6.0-15、V1.6.0-17）内。系统镜像是 `v5.0.23-2026092302edu`（`/etc/version`），和应用版本不是一回事
- 开源仓库 vbot-lab：<https://github.com/VitaDynamics/vbot-lab>（文档要求用分支 `release/V1.6.0`）。GitHub 直连不通，克隆时要加 `git -c http.proxy=http://127.0.0.1:8118`（Mac 的系统代理）。2026-12-06 克隆在 `/tmp/vbot-lab-src`，重启后会被清空
- 狗上的 `aorta`、`ros2` 在非交互 SSH 里不在 PATH。只用 `aorta` 命令行时，设置 `PATH=/opt/vita/aorta/bin:$PATH` 和 `ZENOH_SESSION_CONFIG_URI=/opt/vita/aorta/edu/edu_session.json5` 就够；要用 `ros2` 还需按仓库文档 `docs/getting-started/device-environment.zh-CN.md` 加载 ROS 环境（domain 178，只能在狗本机用）
- 只读查看状态的命令：`aorta topic echo /locomotion/status --count 1`（姿态、运动状态）、`aorta topic echo /bms_state --count 1`（电量、充电器）、`aorta action goals /rcp/execute_task`（有没有任务在执行）

### 9.3 行走脚本 `vbot_walk.py`

- 源码在 Mac 项目的 `robo_dog/vbot_walk.py`，狗上副本在 `/userdata/vbot/ddc/vbot_walk.py`（改动后用 scp 覆盖）
- 固定路线：向前走 5 步 → 原地转 180° → 向前走 5 步，回到起点
- 用法：
  ```bash
  python3 /userdata/vbot/ddc/vbot_walk.py            # 执行前检查并打印任务内容，不发送
  python3 /userdata/vbot/ddc/vbot_walk.py --execute  # 真正执行，狗会动
  ```
  在 Mac 上直接运行（`-t` 让 Ctrl+C 能传到狗上）：`ssh -t vbot@10.20.40.42 'python3 /userdata/vbot/ddc/vbot_walk.py --execute'`
- 默认走法会**边走边修正方向**：读 `/odometry` 里机身的位置和朝向，每走一段（不超过 `SEGMENT_M`，0.5 米）就停下来，对照目标点算出方向偏差并原地转回去，离目标点 5 厘米以内算到达；到达后再把机身摆到指定的朝向。每个动作是单独提交的一个 RCP 任务（`BaseActionCommand`，`MOVE_FORWARD` 或 `ROTATE`），用狗自带的命令行 `aorta action send --json @文件 /rcp/execute_task` 发送。不需要安装 Python SDK
- 加 `--no-correction` 则不读里程数据，只把走、转、走三个 `BaseActionCommand` 节点用依赖关系串成一条链提交。这种走法实测会走偏（见 9.5）
- 修正逻辑可以在 Mac 上用模拟测试，不需要机器狗：`python3 tools/simulate_walk.py`
- **步数是换算出来的**：运动接口只按米和弧度计，没有按步计的接口。脚本里 `STEP_LENGTH_M = 0.2`，5 步就是 1 米。想改距离，改这个常量

### 9.4 注意事项

1. **连着充电器时，狗拒绝一切身体运动**（实测返回 `ADMISSION_CHARGING_BLOCKED`："Cannot execute body movement while the charger is connected"）。脚本发送前会读 `/bms_state`，充电器还连着就不发送
2. `aorta action send` 在任务被拒绝（`ABORTED`）时**退出码仍然是 0**，结果要从输出里的 `Status:` 行和错误 JSON 读
3. 发送前要求 `/locomotion/status` 为 `posture: STANDING`、`motion: IDLE`。脚本不会让狗自动站起或切换模式
4. 关掉终端不会取消任务。脚本在 Ctrl+C、SSH 断开（SIGHUP）、进程被终止（SIGTERM）时会显式执行 `aorta action cancel` 并等待结束状态（实测任务进入 `CANCELED`）。需要立即停下时仍然要靠狗的物理急停开关
5. `task_id` 每次运行都要是新名字（脚本用时间戳生成）
6. 2026-12-06 核对时电量只有 15%，站立待机约半小时后降到 13%。长时间演示前先把电充满
7. 里程数据 `/odometry` 来自 SLAM（激光雷达），约每 200 毫秒更新一次。用之前看 `/slam/status` 的 `odom_status`，`2` 表示正常跟踪。坐标原点是 SLAM 的初始化参考系，不是开机位置，所以只有相对变化有意义。消息里的主位姿不一定是机身位姿，机身的位置和朝向要用 `body_position_in_map` 和 `body_orientation_in_map`

### 9.5 已验证 / 未验证

- ✅ SSH 登录；应用版本、姿态、电量可以读取；`/rcp/execute_task` 在线
- ✅ 脚本的发送、进度显示、被拒绝时报告原因、中断时取消：用"只等待、不占用执行器"的任务在实机上验证过
- ✅ **不修正方向的走法已在实机上跑通两次**（2026-12-06，电量 14% 和 13%，对应现在的 `--no-correction`）：`MOVE_FORWARD` 1 米和 `ROTATE` 180° 都被接受，三个动作依次完成，任务返回 `SUCCEEDED`，脚本退出码 0；走完后狗是站立、空闲状态
- ⚠️ 这种走法**会走偏**：用户看到向前走不是直线。按里程数据的两次读数对比，一整趟结束后离出发点约 0.27 米（没有用尺子核对）
- ⏸ **带方向修正的走法还没有在实机上跑过**（2026-12-06 写好，当时充电器接着，狗拒绝运动）。已验证的部分：修正逻辑在本地模拟中通过（走偏程度每米 0–30° 时，修正后都在出发点 5 厘米以内）；实机上里程数据可以读出机身位置和朝向，发送、被拒绝、取消三条流程正常。第一次实跑要确认：`TURN_SIGN` 对转向方向的假设是否正确（转向方向相反时脚本会自动停止并提示）、小角度 `ROTATE` 准不准、原地转向时位置会不会移动、每段走多远合适
- ⏸ 还没有测量的：每个动作实际用了多长时间、狗实际走了多远

### 9.6 狗和灵巧手的联动（`dexhand_mcp.py`）

目标：有人对狗说话时，由 S100 上的模型生成回答，狗把回答说出来，灵巧手举手打招呼；有人找狗猜拳时，模型决定出什么拳，狗播报结果，灵巧手摆出这个拳。

**为什么这样做**：2026-12-06 录了一次真实对话。狗的语音交互走的是它自带的聊天功能（唤醒词"大头大头"，语音识别和播报由 `baidu_speech_service` 完成）。用户说"我们玩剪刀石头布吧"，狗识别正确，但回答的是自带聊天的内容"哎呀，猜拳这个功能……"，没有调用通过智能体工具接口接入的出拳工具。所以不能靠给狗的智能体写指令来改变它的回答，改为直接用"狗识别到一句话"作为触发信号，回答由我们自己的模型生成。

| 组成 | 位置 | 作用 |
|---|---|---|
| 桥接服务 `dexhand_mcp.py` | 源码在 Mac 项目 `robo_dog/`，狗上副本在 `/userdata/vbot/ddc/` | 运行在狗上。监听狗识别到的话，交给 S100 上的模型，再让狗播报回答、让灵巧手动作。同时提供工具服务（`/mcp`），里面有 `dexhand_throw` 等工具 |
| 回答程序 `bpu_brain.py` | 源码在 Mac 项目 `robo_dog/s100/`，S100 上在 `/opt/ddc/` | 用 BPU 上的 Qwen3-0.6B 生成狗的回答；需要出拳时同时给出这一局的拳。每次调用约 6 秒 |
| 灵巧手打招呼程序 `dexhand_hi.py` | 源码在 Mac 项目 `robo_dog/`，S100 上副本在 `/opt/dexrobot/pyzlg_dexhand-0.1.3/` | 默认举起张开的手并保持指定时间。灵巧手没有手腕，不能摇整只手 |
| 狗到 S100 的免密登录 | 密钥在狗的 `/userdata/vbot/.ssh/ddc_s100`，公钥已加入 S100 的 `/root/.ssh/authorized_keys` | 狗上的服务用它登录 S100，运行模型程序和灵巧手程序 |

**S100 上的模型**（2026-12-06 核对）：

- 现在只使用**编译到 BPU 上运行的 Qwen3-0.6B**：模型文件在 `/opt/swarmx/rps-bpu/oellm_runtime_s100/model/Qwen3-0.6B_w8/`，由地平线的示例程序 `basic_sample` 执行，`/opt/ddc/bpu_brain.py` 负责调用它并整理输出。用法：`printf 一句话 | python3 /opt/ddc/bpu_brain.py [rps]`，输出一行 `SAY <回答>`，带 `rps` 且模型给出了出拳结果时再输出一行 `MOVE <ROCK|PAPER|SCISSORS>`
- `basic_sample` 的几个限制（都是实测得出的）：
  - 每次启动要重新加载模型，约 4.4 秒，之后推理约 1 秒；它只回答一个问题就退出。所以每次调用约 6 秒
  - 多行提示词只能通过启动参数 `--prompt` 传入；从标准输入一次只能读一行。**提示词压成一行后回答质量明显下降**（不管问什么都回答"我来请机械手帮你出拳"），所以不能用"提前启动几个进程待命"的办法来省掉加载时间
  - 等待输入时打印的提示符 `[prompt] <<<` 后面没有换行
  - BPU 内存只够同时加载一份模型：两个进程同时启动时，第二个会报 `Allocate memory failed`、`Failed to initialize oellm runtime, error code: -2`。`bpu_brain.py` 用文件锁让调用排队
  - 默认的采样设置是固定输出。打开随机采样后出拳仍然偏向剪刀，温度高了连回答都会变得不通顺，所以没有用
- 这个模型的能力有限，实测情况：
  - 一般问答：「你好」「你会做什么」回答正确；有的问题会答错（「今天天气怎么样」回答成了"我来请机械手帮你出拳"）
  - 邀请猜拳：回答基本正确（"好呀！我没有手，我来请机械手帮我出拳！"），但**大约三次里只有一次给出出拳结果**，而且偏向剪刀。没有给出时，联动服务改为随机出拳并记一条日志
  - 给模型的提示词写在 `bpu_brain.py` 的 `REPLY_PROMPT` 和 `RPS_PROMPT` 里
- 不再使用的模型：InternVL3.5-1B（程序 `/opt/ddc/internvl_brain`，源码和编译脚本在 Mac 项目 `robo_dog/s100/`，在 CPU 上运行，回答质量比 Qwen3-0.6B 好，每次约 3 秒）、Qwen2.5-0.5B-Instruct（`rps-model/swarmx_rps_model`）。要换回 InternVL，把 `dexhand_mcp.py` 里的 `BRAIN_COMMAND` 改成 `cd /opt/ddc && ./internvl_brain /opt/swarmx/rps-model/InternVL3_5-1B-Q4_K_M.gguf` 即可
- InternVL3.5-1B 没有编译到 BPU：板子上没有能把模型编译成 BPU 格式的工具，BPU 模型只能用厂商预编译的清单里的，清单（`/root/llm/oellm_runtime/model/resolve_model_nash-m.txt`）里没有 InternVL
- 新版 BPU 运行库（`oellm_runtime_s100/lib`，版本 2.0.0）没有导出旧版那套编程接口（`xlm_*`），所以没法照着 `/root/llm/oellm_runtime` 里的示例写自己的常驻程序

反应规则（常量都在 `dexhand_mcp.py` 顶部）：

- 狗每识别到一句完整的话（`/voice/event` 里 `AsrEvent` 的 `is_final=true`，并且没有被判为听错），就触发一次。两次反应之间至少间隔 `REACT_COOLDOWN_S`（8 秒）；上一次反应还没做完时，新说的话不触发
- 一般的话：灵巧手举起张开的手 `HI_SECONDS`（8 秒）；模型生成回答（约 6 秒），狗播报出来；然后狗做预置表演 `GREET_PRESET`（目前是 `actions/RHYTHMIC_SWING.json`）
- 话里带有 `RPS_WORDS`（猜拳、石头剪刀布、剪刀石头布）：模型决定出什么拳。狗先播报模型的回答（回答里没有"机械手"三个字时，改用固定的话 `RPS_LINE`），再播报"机械手出了 X"，同时灵巧手摆出这个拳，保持 2 秒后张开。模型没有给出有效的拳时改为随机出拳，并记一条日志。用一句模拟的话触发时，这个流程约 27 秒
- **服务运行期间会关闭狗自带的聊天功能**（`ANSWER_WITH_MODEL = True`），这样狗的回答只来自模型；服务退出时恢复。启动时加 `--keep-chat` 可以保留狗自带的聊天功能
- 电量低于 `MIN_DANCE_BATTERY`（15%）时，狗不做表演，只记一条日志

运行：

- **开机自启**（2026-12-06 配置）：开机入口是 `/userdata/vbot/init.sh`（新建，源码在 Mac 项目 `robo_dog/init.sh`），它调用 `/userdata/vbot/ddc/start_dexhand_mcp.sh`（源码在 `robo_dog/start_dexhand_mcp.sh`），由后者启动桥接服务。启动脚本带文件锁，不会重复启动。日志在 `/userdata/vbot/ddc/logs/startup.log`，超过 1 MB 会被清空
- 手动启动（后台运行）：在狗上执行 `sh /userdata/vbot/init.sh`。停止：`pkill -u vbot -f '/userdata/vbot/ddc/dexhand_mcp[.]py'`。只检查到 S100 的连接：`python3 /userdata/vbot/ddc/dexhand_mcp.py --check`。启动后不对说话做反应：加 `--no-react`
- 改了 `dexhand_mcp.py` 或 `vbot_walk.py` 之后，用 scp 覆盖狗上的副本，再按上面的命令停止、启动
- 如果服务异常退出，狗自带的聊天功能可能停留在关闭状态。手动打开：`aorta service call /speech_control '{"request_type":4,"enable":true,"mode":0}' --timeout 5`
- 狗的语音策略接口 `/speech_control` 的请求类型容易弄混（2026-12-06 踩过，误关了"连续命令识别"，已恢复）：`2` 查询闲聊状态，`4` 是闲聊（聊天）的开关、由 `enable` 决定开还是关，`5` 查询连续命令识别，`6` 是连续命令识别的开关
- S100 的 Wi-Fi 地址写在 `dexhand_mcp.py` 的 `S100` 常量里，地址变了要改
- 服务启动后会通知狗的智能体重新发现工具。狗的智能体预置了工具连接 `edu-user`，地址是 `http://192.168.127.2:18080/mcp`
- 灵巧手正在握东西时（有 `dexhand_grasp.py` 在运行），出拳会被拒绝
- `robo_dog/device-AGENTS.md` 是之前写给狗智能体的长期指令，已经通过狗的内容接口写入（写入前的原内容为空）。实测狗的日常聊天不按它行事，保留备查

解析狗的命令行输出时要注意：

- `aorta topic echo` 的**消息正文在标准输出，每条消息的分隔线 `--- Message N ---` 在错误输出**。只读标准输出就认不出一条完整的消息，要把两个流合并后再解析（2026-12-06 因此出现过"监听一直在运行，但从来收不到语音事件"的问题）
- 狗的"播放完成"语音事件（`TtsPlaybackCompleteEvent`）发出得很晚，不能用来判断一句话说完了没有。`speak_and_wait` 只确认这句话已经开始播放（`TtsStartEvent`，文字和请求的一致），再按每个字约 0.25 秒（`SECONDS_PER_CHAR`）估算播放时间
- 日志（`/userdata/vbot/ddc/logs/startup.log`）会记下狗听到了什么："听到唤醒词"、"听到一句完整的话"、"听到一句话，但没有听清，不触发"（只记类型，不记内容），以及随后触发的反应、模型的结果和灵巧手失败的原因
- 服务被停止时，会把它启动的语音订阅进程一起关掉。手动运行测试程序时如果自己启动了监听，结束后要把残留的订阅进程清掉

已验证 / 未验证（2026-12-06）：

- ✅ `bpu_brain.py` 在 S100 上可用：一般的话约 6 秒给出回答；猜拳时回答正确，出拳结果时有时无
- ✅ 用一句模拟的话触发的一般流程（"你好"）：BPU 模型生成回答，狗播报，灵巧手举起张开的手，全程约 15 秒
- ✅ 用一句模拟的话触发的猜拳流程（"我们猜拳吧"）：BPU 模型生成回答，没有给出拳，改为随机出"剪刀"，狗播报，灵巧手出剪刀，全程约 27 秒
- ✅ 此前用 InternVL3.5-1B 时，同样的两条流程也跑通过（约 11 秒和 15 秒）
- ✅ 关闭和恢复狗自带的聊天功能（`/speech_control` 请求类型 4）
- ✅ 灵巧手举起张开的手并保持：连续三次成功
- ⏸ **有人真的对狗说话时，整条流程会不会触发**：需要有人对狗说一句话，然后看 `/userdata/vbot/ddc/logs/startup.log`
- ⏸ **关闭狗自带的聊天功能之后，狗还能不能正常识别唤醒词和说话**：文档里说动作模式下闲聊是关闭的而语音命令照常工作，据此推断可以，但没有实测。如果狗不再响应说话，用上面的命令打开聊天功能，或加 `--keep-chat` 启动服务
- ⏸ **狗的预置表演还没有运行过**：需要电量不低于 15%、拔掉充电器、狗处于站立状态。`actions/RHYTHMIC_SWING.json` 在这只狗上是否存在、效果如何，都还没有确认
- ⏸ "狗说一句话实际用多久"是按字数估算的，没有实测过语速
- ⚠️ **灵巧手的摆动默认关闭**：让四指反复屈伸时，偶尔会触发手指的堵转保护（三次里有一次）。需要摆动时运行 `python3 dexhand_hi.py --wave`
- ⏸ **"比心"手势没有做**：单手比心需要拇指尖顶到手指上。这类接触在今天触发过灵巧手的堵转保护，之后拇指根关节一度异常（见 5.2 第 16–18 条），所以没有尝试
- ⏸ 重启后的自动启动还没有实测：启动脚本、开机入口的调用方式、文件锁都已在不重启的情况下验证过，但没有重启狗来确认系统确实会调用 `init.sh`。这是官方文档说明的机制，狗上调用它的系统服务定义没有权限查看

## 10. 宇树 G1 人形机器人（2026-12-06 调查）

### 10.1 现状：Wi-Fi 能 ping 通，但 DDS 控制接口连不上

- G1 在局域网里的地址是 `10.20.40.100`（2026-12-06 由路由器分配，未确认是有线还是无线）。Mac 和 S100 都能 ping 通。
- 但它除了 ICMP 之外不发任何包：在 S100 上抓包 60 秒，没有收到它发出的一个非 ICMP 包；常见 TCP 端口全部拒绝（connection refused）。
- S100 上已装好官方 SDK：`/opt/swarmx/g1-sdk/`。`python/` 下是 `unitree_sdk2py` 和 `cyclonedds 0.10.2`，`cyclone/` 是 CycloneDDS 0.10.2 库。运行前设 `PYTHONPATH=/opt/swarmx/g1-sdk/python`。
- 只读探测（`/opt/swarmx/g1-sdk/probe.py` 和 `g1_walk.py check`）都返回 `GetFsmId code=3102`。3102 是 SDK 的 `RPC_ERR_CLIENT_SEND`（`rpc/internal.py`）：DDS 写请求时找不到匹配的接收者，也就是根本没连上 sport 服务；不是超时（超时是 3104）。同时 `rt/lowstate`、`rt/pressuresensorstate` 都收不到。
- 机器人的内部地址 `192.168.123.161` 可以经 10.20.40.100 路由 ping 通（`ip route add 192.168.123.0/24 via 10.20.40.100`），该地址上 DDS 端口是开的（UDP 7400/7401/7410/7411，以及域 1–5 的多组端口）。
- 但向 `192.168.123.161:7410–7426` 发单播 SPDP，没有任何应答。判断：G1 上的 DDS 只绑定在**内部开发者网口**（192.168.123.161 所在网卡）上，对外的 10.20.40.100 接口不承载 DDS（CycloneDDS 按网卡绑定，从 10.20.40.100 收到的包进不了 DDS socket）。
- 结论：**必须用网线连 G1 的开发者 LAN 口**（内部 192.168.123.0/24）。10.20.40.100 这条路只用于 App/云端，不走 SDK。
- 2026-12-06 后续：网线接到 S100 的 eth1 后 DDS 立即通了，详见 10.2。

### 10.2 有线连接方法

- 实际接线（2026-12-06）：G1 背部的 LAN 口接到了 S100 的 **eth1**（原来接狗的那个口），不是 eth0。eth0 仍是空的。
- eth1 上同时有两个地址：`192.168.127.10/24`（狗的内网，保留）和 `192.168.123.100/24`（G1）。配置：
  ```bash
  ip addr replace 192.168.123.100/24 dev eth1
  ping -c 3 192.168.123.161
  ```
  （`g1_link_up.sh` 也可以用：`sh /opt/swarmx/g1-sdk/g1_link_up.sh eth1`。）
- **关键坑**：一块网卡有多个 IP 时，CycloneDDS 默认选第一个（这里是 `192.168.127.10`），SPDP 包发不到 G1，仍然返回 3102。必须让 DDS 绑定 `192.168.123.100`。`g1_walk.py` 会自动在网卡上找 `192.168.123.x` 的地址，并用 `<NetworkInterface address="192.168.123.100"/>` 配置（只写 address、不写 name；name + secondary address 会报 `do not match the same interface`）。也可以手动 `--address 192.168.123.100`。
- 连通后的读数：`GetFsmId` 返回 `(0, 802)`，`rt/lowstate` 正常（`mode_machine=5`，35 个电机，rpy 接近 0）。`rt/pressuresensorstate` 仍然没有数据（这台可能没发布这个 topic）。
- 如果网线接好、能 ping 通 192.168.123.161，但 `check` 仍然返回 3102：确认 G1 不在 Debug（低层调试）模式；另外先断开手机 App，App 可能占着控制权。仍不行时加 `--peer 192.168.123.161` 试单播发现。

### 10.3 行走脚本 `g1_walk.py`

- 源码在 Mac 项目的 `robo_dog/g1_walk.py`，S100 上的副本是 `/opt/swarmx/g1-sdk/g1_walk.py`（改动后用 scp 覆盖；`tools/g1_link_up.sh` 同理）。
- 用法（在 S100 上）：
  ```bash
  cd /opt/swarmx/g1-sdk
  PYTHONPATH=/opt/swarmx/g1-sdk/python python3 g1_walk.py check --interface eth1
  PYTHONPATH=/opt/swarmx/g1-sdk/python python3 g1_walk.py walk --interface eth1                  # 只打印计划
  PYTHONPATH=/opt/swarmx/g1-sdk/python python3 g1_walk.py walk --interface eth1 --execute        # 向前走两步
  PYTHONPATH=/opt/swarmx/g1-sdk/python python3 g1_walk.py walk --interface eth1 --execute --distance 0.4
  PYTHONPATH=/opt/swarmx/g1-sdk/python python3 g1_walk.py greet --interface eth1 --execute       # 挥手打招呼
  PYTHONPATH=/opt/swarmx/g1-sdk/python python3 g1_walk.py greet --interface eth1 --execute --action-id 25
  PYTHONPATH=/opt/swarmx/g1-sdk/python python3 g1_walk.py stop --interface eth1 --execute
  PYTHONPATH=/opt/swarmx/g1-sdk/python python3 g1_walk.py stand --interface eth1 --execute
  ```
- "两步"没有对应的 SDK 接口：运动接口只按米和速度计。脚本按一步 0.3 米估算，两步 = 0.6 米，用 `SetVelocity(0.3, 0, 0, 2.0)` 发一条带时长的速度指令，再补一条 `SetVelocity(0,0,0,1)`；`--step-length` / `--speed` / `--distance` 可调。
- 默认只读；`--execute` 前有 3 秒倒计时，Ctrl+C/SIGTERM 会发 StopMove。当前 FSM 为 0/1/3（零力矩/阻尼/坐下）时拒绝走，`stand --execute` 会先 Damp 再 Squat2StandUp。
- `greet` 用 `G1ArmActionClient.ExecuteAction(action_id)`：`25` = wave_under_head，`26` = wave_above_head（默认），`27` = shake_hand。`GetActionList` 还能列出 blow_kiss、both_hands_up、high_five、hug、make_heart、refuse、ultraman_ray、box_* 等动作。
- **注意**：`LocoClient.SetTaskId(0)`（`WaveHand()`）在 FSM 802 下虽然返回 0，但手臂完全不动，不能拿它当挥手。`ExecuteAction` 会阻塞到动作结束（约 7 秒），所以客户端 timeout 给 15 秒。
- 无硬件时用本机的 mock sport 服务（临时写在 `/tmp/mock_sport.py`）验证过完整的 RPC 流程：GetFsmId 返回 500、SetVelocity 的 JSON、StopMove 都正确。

### 10.4 G1 可用的功能（SDK 层）

- 运动（`g1.loco.LocoClient`）：`GetFsmId`、`SetFsmId`、`SetVelocity`/`Move`、`StopMove`、`Damp`、`Start`、`Sit`、`Squat2StandUp`、`Lie2StandUp`、`ZeroTorque`、`SetStandHeight`（`HighStand`/`LowStand`）、`SetBalanceMode`、`SetTaskId`（`WaveHand` 挥手、`ShakeHand` 握手）。
- 手臂动作（`g1.arm.G1ArmActionClient`）：`ExecuteAction(action_id)`，预置动作有 release arm、two-hand kiss、left/right kiss、hands up、clap、high five、hug、heart、right heart、reject、right hand up、x-ray、face wave、high wave、shake hand。
- 语音（`g1.audio.G1AudioClient`）：TTS、ASR、播放 wav、音量、RGB 灯。
- 低层：订阅 `rt/lowstate`（35 个电机槽、IMU、mode_machine）、`rt/pressuresensorstate`（12 路足底压力）；也可以通过 `rt/lowcmd` 直接控关节（风险高，没有使用）。

### 10.5 已验证 / 未验证

- ✅ 有线连接（eth1）后 DDS 通了：`GetFsmId` 返回 `(0, 802)`，`rt/lowstate` 正常，35 个电机，rpy 接近 0。
- ✅ **G1 实机挥手成功**（2026-12-06）：`ExecuteAction(26 wave_above_head)` 返回 0，约 7.3 秒；采样右臂肩/肘最大偏差约 2.6/1.98 rad，结束后回到原位。`SetTaskId(0)` 在 FSM 802 下不动。
- ✅ SDK 在 S100 上可导入；DDS 初始化、订阅、RPC 客户端代码可以运行。
- ✅ 用 mock sport 服务验证了行走脚本的完整 RPC 流程（walk / greet / stand / stop）。
- ✅ 确认 10.20.40.100 只回 ICMP；Wi-Fi 路径下 DDS 没有任何应答，3102 的表义已核对。
- ⏸ **实机行走还没有跑过**：接线和挥手已通，`walk --execute` 还没在真机上跑。
- ⏸ 还没测"两步"实际走多远（0.3 米/步是估算）。
- ⏸ `rt/pressuresensorstate` 没有数据，足底压力读不到。
