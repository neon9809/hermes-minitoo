---
name: divoom-minitoo
description: Use when Divoom MiniToo 点音 speaker comes up; status display.
version: 0.1.10
author: neon9809
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [bluetooth, ble, divoom, minitoo, speaker, display, a2dp, pipewire]
    related_skills: [home-assistant-audit]
---

# Divoom MiniToo（点音）蓝牙音箱：从电脑/NAS 直连控制

把 Divoom MiniToo 当成一块 160×128 的像素屏 + 5W 喇叭 + 蓝牙数据端点来用：**不用点音 App、不用账号、不碰 Divoom 云**。
纯协议层（BLE GATT / 经典 SPP / A2DP），所有结论都在真机（固件 2.4.0）上验证过，并且是让用户当场看屏幕/听声音确认的。
不涉及固件刷写——杰理（JieLi）方案的 SDK 不开放，能玩的就是这套很丰富的协议。

这个目录是自包含的：`SKILL.md` + `scripts/` + `references/`，任何能跑 Python 的机器都能用（不依赖 Hermes）。
整个目录直接打包发给别人即可。

## When to Use

- 用户提到 点音 / Divoom / MiniToo / 蓝牙小音箱 / 歌词音箱，想连上去、看它暴露了什么、推东西到屏幕上
- 要往音箱推：图标通知、亮度、熄屏、自定义图片/动画、提示音/A2DP 音频
- 想把它接进 Home Assistant / Hermes / 定时任务做"状态面板"
- Don't use for：其他型号的点音设备（TimeBox/Ditoo 是 16×16，协议不同代，看 references/sources.md 里的老项目）

## Prerequisites

- Python 3.10+，`pip install bleak pillow`（Pillow 只有 `animate` 需要）
- Linux：BlueZ ≥5.50（`bluetoothctl`、`busctl`、`hcitool`）；macOS：bleak 直接用，但地址是 CoreBluetooth UUID、首次调用要过系统蓝牙授权、音频走 CoreAudio——先读 `references/macos.md`；`--spp`/`a2dp_play.sh` 仅 Linux
- 音频（可选，仅 Linux）：`apt install -t bookworm-backports pipewire-audio libspa-0.2-bluetooth wireplumber`
  无桌面/无登录会话的 NAS 还要 `scripts/wireplumber-systemwide.conf` → 复制到 `/etc/wireplumber/wireplumber.conf.d/99-systemwide.conf`
  （否则 WirePlumber 因为"没有 seat"不启动蓝牙监听，A2DP 端点注册不上；`scripts/a2dp_play.sh` 会自动做这一步）

示例设备（协议验证用）：MAC `B1:21:81:8F:74:59`，BLE 名 `Divoom MiniToo-App`，经典名 `Divoom MiniToo-Audio`，固件 2.4.0。你的音箱地址不同——不传 `--mac`，`discover` 会按名字前缀 `Divoom` 自动找。

**macOS（真机验证）**：BLE 控制一套代码直接可用；`--spp`/`a2dp_play.sh`（PipeWire）不可用，音频改走 CoreAudio——`sounddevice` 按设备名绑定音箱播放，不碰系统默认输出。`discover` 打印的是 CoreBluetooth UUID 而非 MAC，`--mac` 传 UUID（或写在 `~/.hermes/minitoo-status.json` 的 `speaker.ble_uuid`）。首次需系统蓝牙授权（调用会静默阻塞直到弹窗被点掉）+ `scripts/pair_macos.sh` 配对 A2DP。细节见 `references/macos.md`。

把它当 Hermes 状态显示屏 + 提示音用：`scripts/minitoo_status.py`（LaunchAgent 守护进程，接 `hooks.outbound`），`./install.sh` 一键安装；设计、配置、坑全在 `references/status-display.md`。
0.1.9 起守护进程还是一个**服务中枢**：其他技能的长驻服务注册一条即可由它开机拉起/看门/启停（`minitoo.py services`，接口见 `references/service-hub.md`）。

## How to Run

路径以本 skill 目录为根（装到 Hermes 时是 `~/.hermes/skills/<分类>/divoom-minitoo`）：`S=./scripts`；用目录内 venv 的解释器 `P=.venv/bin/python`（`./install.sh` 创建；下文的 `python3` 替换为 `$P`）。

```
terminal("python3 $S/minitoo.py discover")                         # 找音箱（BLE 广播名 Divoom…-App）
terminal("python3 $S/minitoo.py info")                              # 只读查询，无副作用
terminal("python3 $S/minitoo.py listen 10")                         # 原始帧，含设备主动广播
terminal("python3 $S/minitoo.py brightness 30")                     # 亮度 0-100，回读确认
terminal("python3 $S/minitoo.py screen off")                        # 熄屏 / on 亮屏
terminal("python3 $S/minitoo.py notify wechat '你好'")               # 24 种图标之一 + ≤128B 文字，闪 1-3 s
terminal("python3 $S/minitoo.py json '{\"Command\":\"WhiteNoise/Get\"}'")
terminal("python3 $S/minitoo.py raw bd 34 02")                      # 设备音量 0-15（02=2）
terminal("python3 $S/minitoo.py animate --speed 150 a.png b.png c.png")   # 160x128 动画，自动缩放居中
terminal("python3 $S/make_chime.py chime.wav --volume 0.25")        # 纯 stdlib 生成双音提示音
terminal("$S/a2dp_play.sh --volume 0.12 --dev-vol 2 chime.wav")     # A2DP 推音频（Linux，自动建连）
terminal("$S/pair_macos.sh && $S/ca_volume.py Divoom 0.2")           # macOS：配对 A2DP + 钉音量 3/15
terminal("python3 $S/minitoo.py status")                          # 状态守护进程在显示什么
```
库用法：`from minitoo import MiniToo; async with MiniToo(mac) as d: await d.notify(ICONS["telegram"], "DONE")`。
`assets/hermes/` 里有可直接试的素材：`f0..f7.png`（8 帧像素赫尔墨斯，`--speed 150`）和 `logo_full.png`（单帧头像）。
`SKILL.md` 开头的 frontmatter 是给 Hermes/其它 agent 看的；人直接读下面的正文和 `references/protocol.md` 即可。

## Quick Reference（协议核心，细节在 references/protocol.md）

- BLE：服务 `49535343-fe7d-4ae5-8fa9-9fafd205e455`，写 `…8841-43f4…`，应答/广播从 `…1e4d-4bd9…` 出来；无需配对
- BLE 信封：`FE EF AA 55 | LEN LE16 | 01 | PKT LE32 | CMD | ARGS | CS LE16`，每包必收 ACK `…04 33 55 PKT`
- 明文帧（SPP 用；BLE 直接写会被忽略）：`01 LEN_LE16 CMD ARGS CS_LE16 02`，CS = Σ(LEN两字节+CMD+ARGS)
- 应答：`01 LEN 04 <echo> 55 <payload> CS 02`，JSON 应答 echo=0x01
- 已验证：GET 09/13/0B/71/15/76/31/A2/B4、EXT bd 18/27/13/2B、JSON GetStorageStatus/WhiteNoise/Get、
  `Channel/SetBrightness`（JSON，精确）、`bd 2f 00|01` 熄/亮屏、`0x50 [icon][len][utf8]` 通知、`bd 34 <vol>` 音量、
  `0x8B` 自定义动画（JPEG 160×128）、A2DP 推流
- 一次只接一个控制端：脚本用完即断；手机 App 连着时经典通道（SPP/A2DP）会被抢

## Procedure

1. **找设备**：`discover`。找不到 → 让用户确认音箱开机、没被手机 App 占着；Linux 用 `bluetoothctl devices`、macOS 用 `blueutil --inquiry 10` 交叉验证经典蓝牙 MAC。完成标准：打印出地址（Linux 是 MAC，macOS 是 UUID）+ `Divoom …-App`。macOS 第一次调用若静默挂起，是系统在等蓝牙授权弹窗，见 Pitfalls。
2. **只读摸底**：`info` + `listen 8`。完成标准：GET 有 reply、能看到 2 秒一次的心跳帧。
3. **动手前先问用户**：音箱屏幕/喇叭是用户能直接看到的，让他盯着屏幕再做可见操作；有副作用的命令（工具视图、游戏、相册、动画）先说明后果。
4. **可见操作**：亮度 → 通知 → 熄屏/亮屏 → 动画 → 音频。每步后**让用户描述屏幕/听到什么**，不要只凭设备 ACK 下结论。
5. **收尾**：亮度恢复（`brightness 99`）、设备音量恢复（`raw bd 34 08`）、断开连接；若进了工具/游戏/相册视图，提醒用户按机身键回表盘。

## Pitfalls（全是真机踩出来的）

- **不是 ESP32**：杰理 JL 方案 + ISSC 透传 BLE 模组，固件闭源；可玩的是协议层
- 一次只接一个控制端：脚本连着时手机 App 连不上；手机开着自动回连会抢走经典通道（表现为 A2DP 连上 1 秒就断、SPP 超时）
- 原始 `0x32` **不是绝对亮度**（40→5、99→0、7→5），只用 JSON `Channel/SetBrightness` 再用 `0x31` 回读
- JSON 命令走经典 SPP **不落地**（亮度 60 无效、无应答），BLE 上一切正常 → 命令一律走 BLE
- **sleep 系列 opcode（0x40/0xA3/0xA4/0xAD/0xAE）会把设备卡到断电重启**，别碰
- 工具视图/游戏/相册进去后**没有"回表盘"的软件命令**，只能按机身键；秒表/倒计时会响
- 通知图标只有 24 个预设（`minitoo.py::ICONS`），自定义图标走 `0x3C` 会让设备重启，别试
- 动画画布 160×128，头部格子数必须是 `08 0A`（不是 80 A0），JPEG 用基线编码；上传约 6 KB/s，30 KB 约 5 s
- `0x8F` 相册上传会混进出厂照片轮播，做"状态显示"用 `0x8B`
- A2DP：`bluetoothctl connect` 只会挂上 BLE，A2DP 要用 D-Bus `ConnectProfile(0000110b)`；**先挂 BLE 再连 A2DP**，否则音箱 1 秒内断开
- A2DP 的 sink 音量会通过 AVRCP 绝对音量写到音箱（0.35 → 屏显 5/15），夜里把 sink 音量压到 0.12 左右
- PipeWire 在无桌面 NAS 上要用 `main-systemwide` profile，否则蓝牙监听不启动（见 Prerequisites）
- 设备 2 秒一次心跳 `04 F7 55 4E 6F 62 …`（BlueZ 上可见；macOS/CoreBluetooth 静听收不到，存活检查得发 `09` 探测），解析时别把它当应答
- **A2DP 出声时若 BLE 中央还连着，音箱 BLE 串口挂死**（无心跳、无 ACK），只能断电重启；放音前先断 BLE，放完再连（固件 2.4.0，macOS 真机复现）
- **断连后 1–2 s 内立刻重连也可能挂死**（守护进程被 kill 后瞬间重启时复现），**放音结束后 ~2 s 内重连同样会**（成功的周期都在 10 s 以上）：普通断连等 5 s，放音后等 15 s；连上 3 次都无 ACK 就判定挂死，等用户断电重启，别反复冲击
- macOS：配对后第一次 connect 只起 ACL/AVRCP，要 disconnect→connect 一次 A2DP 才出现；音量以 CoreAudio 每设备音量为准（AVRCP 绝对音量会覆盖 `BD 34`）；新配对音箱会被设成系统默认输出，记得切回
- macOS 第一次蓝牙调用不报错而是无限期挂起：系统在等「蓝牙」权限弹窗（署名 `osascript`，即网关树的责任进程）。先用 `log show` 查 tccd 的 `AUTHREQ_PROMPTING … kTCCServiceBluetoothAlways`，让用户点允许后重跑（references/macos.md §2）
- **`launchctl kickstart -k` 杀不死僵死的守护进程**：plist 主进程是 osascript 包装器，python 是它的孙进程，kickstart 只杀 osascript，僵死的 python 会继续占着 8765，新实例每秒报 `Address already in use` 重试到超时。处置：`pkill -f minitoo_status.py`（TERM 不行就 -9），launchd 的 KeepAlive 会自动重新拉起，不用手动 kickstart
- macOS `blueutil --connect` 第一次只挂 ACL/AVRCP、A2DP 不起：`--disconnect` 再 `--connect` 一次才出现；且 macOS 会把音箱设成系统默认输出，用 SwitchAudioSource 切回去（references/macos.md §4–5）

## Verification

- BLE 控制面：`info` 全部有 reply；`brightness 30` 后 `raw 31` 返回 `1e`；用户目视确认亮度/通知/动画
- 音频：Linux `hcitool con` 看到一行 `ACL B1:21:…` + `a2dp_play.sh` 退出码 0；macOS `system_profiler SPBluetoothDataType` 的 Services 含 `A2DP` 且 sounddevice 指定设备播放退出 0；两种平台都以用户听到提示音为准
- 动画：`animate` 打印 `OK after N chunks`，且用户看到画面切换；黑屏 = 头部尺寸写错
- 状态窗口：`minitoo.py status` 显示 `BLE connected · shown=idle:HH:MM`；合成事件走完 工作中→需要你(+Ping)→已完成(+Glass)，日志里 BLE 在放音前后自动断开/重连（见 references/status-display.md）
