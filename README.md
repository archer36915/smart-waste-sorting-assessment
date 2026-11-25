# 智能垃圾分拣上位机

基于 YOLOv8 的传送带垃圾识别与分拣控制上位机。摄像头/视频帧经 YOLO 推理得到四类垃圾，
在连续多帧判定稳定后，通过二进制协议把分拣指令下发给下位机；**只有收到下位机的
`ACTION_DONE` 才会计数**，识别结果本身不产生计数。

## 系统架构

```text
视频文件 / 摄像头
      │  BGR 帧
      ▼
FrameSource ──► YoloDetector(best.pt) ──► Detection(waste_type, box, conf)
                                                │
                                                ▼
                                     SortingController（状态机）
                                     稳定判定 / 满载检查 / 序号 / 超时重发
                                                │  Packet.encode
                                                ▼
                            TcpTransport（模拟下位机）或 SerialTransport（Nano）
                                                │  AA 55 … 字节流
                                                ▼
                                     StreamParser.feed → ACK / ACTION_DONE
                                                │
                                                ▼
                                   计数 +1 · 料箱状态 · UI 日志
```

界面（PyQt5）只负责显示与投递请求；读帧、推理、通信全部在 `SortingWorker` 工作线程里，
主线程不承担任何阻塞 IO。

## 功能与实现位置

| 模块 | 文件 | 关键实现 |
|---|---|---|
| 协议封包 / 拆包 | `app/protocol.py` | `Packet.encode`、`StreamParser.feed` |
| 分拣状态机 | `app/controller.py` | 稳定判定、超时重发、幂等计数、满载拦截、压缩指令 |
| YOLO 适配 | `app/detectors.py` | 类别三级映射、置信度排序、原始帧直传 |
| 视频输入 | `vedio/video_module.py` | 逐帧读取、结尾信号、按帧跳转、重播 |
| 界面 | `app/ui.py` | 视频选择、摄像头切换、分色日志、状态与计数看板 |
| 后台线程 | `app/worker.py` | 帧循环、限速、切源、退出清理（框架自带） |
| 下位机模拟 | `simulator/` | TCP 服务、分片发送、每第 6 次分拣发 `BIN_FULL` |

## 快速开始

### Docker（推荐，验收使用）

```bash
docker compose up --build
```

浏览器打开 `http://localhost:6080/vnc.html?autoconnect=1&resize=scale`。

### 本机调试

依赖互相锁死（`opencv-python 5` 在 Python ≥3.9 要求 numpy≥2，而 `torch 2.4.1` 只兼容
numpy 1.x），因此必须使用 **Python 3.8**：

```bash
conda create -n sort38 -c conda-forge python=3.8 -y
conda activate sort38
python -m pip install -r requirements-local.txt
```

两个终端分别启动下位机模拟器与上位机：

```bash
python -m simulator.lower_simulator
python -m app.main --auto-start
```

## 通信协议

帧格式（详见 [PROTOCOL.md](PROTOCOL.md)）：

| 字段 | 长度 | 说明 |
|---|---:|---|
| HEADER | 2 | 固定 `AA 55` |
| LENGTH | 1 | `COMMAND + PAYLOAD` 字节数，范围 1–64 |
| COMMAND | 1 | 命令字 |
| PAYLOAD | N | 参数 |
| CHECKSUM | 1 | 从 LENGTH 起累加的低 8 位 |

示例：分拣指令「序号 0x11，类型 0x03」编码为 `AA 55 03 01 11 03 18`，
校验 `(03+01+11+03) & 0xFF = 0x18`。

设计要点：

- **LENGTH 含 COMMAND**，因此 payload 上限是 63 字节而不是 64；超限抛 `ValueError`。
- **序号 8 位回绕**（`(seq + 1) & 0xFF`），下位机按序号去重，重发不会被重复执行。
- **校验失败只丢 1 字节**而不是整帧，让窗口滑动到下一个候选帧头，避免连带吞掉后续合法帧。

## 关键设计

### 1. 流式拆包：半包、粘包与重同步

TCP 是字节流，一次 `recv` 可能是半帧、五帧或夹杂噪声。`StreamParser` 维护字节缓冲区，
循环执行「找帧头 → 判长度 → 等足量 → 验校验 → 切帧」，直到缓冲区内再没有完整帧。
两处细节决定健壮性：

- 缓冲区末尾若只剩 `0xAA`，必须保留：帧头可能正好被切在两字节之间，丢掉这帧就永久丢失。
- 校验错时 `del buffer[:1]`，只丢一个字节重新找帧头；丢整帧会连带吞掉紧随其后的合法帧。

### 2. 分拣状态机

```text
IDLE ──连续 3 帧同类──► WAIT_ACK ──ACK──► EXECUTING ──ACTION_DONE──► COOLDOWN
                         │                                          │
                         └──超时重发 2 次仍失败──► ERROR          连续 3 帧无目标
                                                                    ▼
                                                                  IDLE
```

- **稳定判定**：同类别连续 3 帧才下发，中途出现别的类或空帧立即清零，过滤单帧误检。
- **超时重发**：`poll` 里按时间判断，重发时 `wait_for_reply=False`，否则重试计数会被清零而无限重试。
- **幂等计数**：处理完 `ACTION_DONE` 立即把 `_active_sequence` 置 `None`，重复的完成帧对不上号。
- **满载拦截**：`BIN_FULL` 后该类不再下发，但状态进入 `COOLDOWN` 而不是 `IDLE`，避免立即重试刷屏。
- **压缩指令**：累计确认数达到阈值后下发一次 `START_COMPRESS`，进入 `COMPRESSING`，物体离开后回 `IDLE`。

### 3. YOLO 适配

`best.pt` 的 14 个融合类别先映射为类名，再经 `DEFAULT_CLASS_MAP` 归并到四类垃圾。
未配置的类别跳过而不是抛异常，避免一帧出现陌生物体就中断整个识别线程；结果按置信度降序返回，
上层取第一个作为主目标。

### 4. 视频输入

`read()` 在文件末尾和单帧解码失败时都返回 `(False, None)`，**不自动回到开头**——工作线程靠这个
信号发出「播放结束」并停止计时，自动循环会让程序永远收不到结束事件。`restart()` 复用
`seek_frame(0)`，跳转前校验范围，越界返回 `False`。

### 5. 界面

左侧检测画面，右侧识别结果、四类计数（带色点与料箱状态胶囊）、通信日志。
日志按 `TX` / `RX` / 告警分色，便于核对抓包；底部为输入源切换与运行控制。

## 测试

```bash
python -m unittest discover -s tests -v
```

当前 **22 条全部通过**（公开测试 10 条 + 补充 12 条）：

| 测试文件 | 覆盖内容 |
|---|---|
| `tests/test_protocol.py` | 逐字节到达、噪声与坏校验后的重同步 |
| `tests/test_controller.py` | 完整分拣周期、超时重试、满载拦截 |
| `tests/test_cv_detector.py` | 假模型接口适配、视频读取与跳转、参数校验 |
| `tests/test_protocol_edges.py` | payload 上限 63/64、空 payload、未知命令、长度 0/65、纯噪声 |
| `tests/test_controller_edges.py` | 重复完成帧不重复计数、满载只影响本类、压缩只发一次、重置 |

实机联调数据（CPU，`assets/assessment_demo.mp4` 396 帧）：单帧推理约 31 ms，
共发出 6 条分拣指令、收到 13 帧回复（6 ACK + 6 ACTION_DONE + 1 BIN_FULL），
界面计数合计 6，与模拟器 `sort_count` 一致。

## 目录结构

```text
app/            协议、状态机、检测器、传输层、工作线程、Qt 界面
vedio/          视频文件输入源（沿用原比赛目录名）
simulator/      TCP 下位机模拟器与协议参考实现
tests/          公开测试与补充边界测试
assets/         考核演示视频
Predict/        YOLO 权重 best.pt
compose.yaml    Docker 编排（上位机 + 模拟下位机 + VNC）
```

## 已知限制

- CPU 单帧推理约 31 ms，20 fps 素材需要在 50 ms 内完成一帧，接近上限；接入摄像头时帧率会低于 30。
- 模拟下位机每第 6 次分拣固定发一次 `BIN_FULL`，该类需要点击「重置统计」才会恢复下发。
- 摄像头路径只做了设备打开与切换验证，未接入真实工业相机；串口传输层保留了 Nano 适配，但未在板卡上实测。
- `best.pt` 的类别名来自比赛数据集（如 `bottolad`、`yangleduo`），映射表按拼写原样保留。

## AI 使用说明

本项目允许使用 AI。AI 用于方案讨论、边界用例梳理与文档整理；所有代码均在本地实际运行，
经单元测试与端到端联调验证，协议编解码、状态机流转、YOLO 输出解析等核心流程可现场讲解与修改。

## 提交内容

- 3–4 分钟运行录屏；
- 6–10 页设计说明与流程 PPT；
- 可访问的 GitHub 源码仓库（本仓库）。
