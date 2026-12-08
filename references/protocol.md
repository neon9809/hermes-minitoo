# Divoom MiniToo 协议笔记（真机验证版）

验证设备：Divoom MiniToo，固件 2.4.0，BT 5.3 双模，1.77" TFT 128×160（横用 160×128），5W。
验证日期：2026-12-04；控制端：Debian 12 NAS + Realtek RTL8761BU 适配器，BlueZ 5.66，Python 3.11 + bleak 3.1。
标注：✅ 本机验证；📚 公开逆向资料（bugzmanov/divoom-minitoo 等）记载、本机未试；❌ 不可用。

## 1. 设备指纹

| 项 | 值 |
| --- | --- |
| BLE 广播名 / 经典名 | `Divoom MiniToo-App` / `Divoom MiniToo-Audio`（同一 MAC） |
| BLE 广播服务 | 0xAF30（= 49535343-fe7d-… 的 16-bit 别名，ISSC/Microchip Transparent UART） |
| SoC | 杰理 JieLi（SDP 服务名 JL_SPP / JL_HFP / JL_HID / JL_A2DP），**不是 ESP32** |
| 固件 | 2.4.0（Device ID: VID 0x05D6 PID 0x000A，Modalias `v05D6p000Ad0240`） |
| 配对 | BLE 无需配对；经典 Just Works（bluetoothd 自动，不落 Bond） |

## 2. 暴露的端点

### BLE GATT（✅ bleak 直连 2–7 s，MTU 实测 244）

Service `49535343-fe7d-4ae5-8fa9-9fafd205e455`，只有一个服务：

| 特征 | handle | 属性 | 实测用途 |
| --- | --- | --- | --- |
| `49535343-8841-43f4-a8d4-ecbe34729bb3` | 0x000c | WRITE, WRITE-NR | 主机→设备，写 BLE 信封（长包按 MTU-3 分片，模组按流重组） |
| `49535343-1e4d-4bd9-ba61-23c647249616` | 0x000e | WRITE-NR, NOTIFY | 设备→主机，所有应答/广播，单包见 240 B |
| `49535343-aca3-481c-91ec-d85e28a60318` | 0x0007 | WRITE, NOTIFY | 控制位，未见数据 |
| `49535343-6daa-4d02-abf6-19569aca69fe` | 0x000a | READ | 读出空 |

### 经典蓝牙（✅ SPP 读通；JSON 写不落地）

UUID：SPP 00001101（RFCOMM **ch1** 可控，ch10 只回显）、A2DP Sink、AVRCP CT/TG、HFP、ANCS 00001133、PnP、厂商 `fe010000-1234-5678-abcd-00805f9b34fb`。
连法：先 `bluetoothctl connect`（挂 BLE），再 D-Bus `org.bluez.Device1.ConnectProfile("0000110b-…")` 建 A2DP；直接 ConnectProfile 会 1 秒内被音箱断开。
A2DP 用 PipeWire 1.4.2（bookworm-backports）+ WirePlumber `main-systemwide` profile（无桌面环境必须），编码 SBC。

## 3. 帧格式

```
明文帧（SPP 直接用；BLE 上明文被忽略）
  01 | LEN_LO LEN_HI | CMD | ARGS… | CS_LO CS_HI | 02
  LEN(请求) = 2 + 1 + len(ARGS)      LEN(应答) = 2 + 1 + len(ARGS) + 2（含校验）
  CS = (LEN_LO + LEN_HI + CMD + ΣARGS) & 0xFFFF
  新固件不做 01/02/03 转义

BLE 信封（iOS App 格式，写 8841，应答从 1e4d 出来是明文帧）
  FE EF AA 55 | LEN LE16 | 01 | PKT LE32 | CMD | ARGS… | CS LE16
  LEN = 1 + 4 + 1 + len(ARGS) + 2 ；CS = 头之后所有字节之和
  每个信封必收 ACK：01 09 00 04 33 55 <PKT LE32> CS 02

应答：01 LEN 04 <echo_cmd> 55 <payload> CS 02 ；JSON 应答 echo=0x01，正文带 \t\n 缩进
主动广播：每 ~2 s 心跳 01 0D 00 04 F7 55 4E 6F 62 02 B8 6A 45 00 …；
          连接后某刻推开机配置快照（Sys/DevUpdateConf、Channel/SetBrightness、Tomato/GetList、Channel/DeviceGetMyClock、TimePlan/GetPlan、Device/GetFileVersion）
```

## 4. 命令矩阵

### ✅ 本机验证（BLE）

| 功能 | 命令 | 备注 |
| --- | --- | --- |
| GET 音量 | `09` → 1 B，0–15 | |
| GET 工作模式 / 播放状态 / 工具 / SD / 名称 / 亮度 / 睡眠场景 / SD 曲目 | `13` `0B` `71` `15` `76` `31` `A2` `B4` | 全部有应答 |
| EXT 查询 | `BD 18` `BD 27` `BD 13` `BD 2B` | 有应答；BD 2B 的 11 B 载荷含义未知 |
| JSON GET | `Device/GetStorageStatus` `WhiteNoise/Get` | WhiteNoise 暴露 8 通道音量数组 |
| **亮度 0–100** | JSON `{"Command":"Channel/SetBrightness","Brightness":N}` | 无应答但精确落地，`31` 回读；用户目视确认 |
| **熄屏 / 亮屏** | `BD 2F 00` / `BD 2F 01` | 用户目视确认 |
| **图标通知** | `50 [icon] [len] <utf8 ≤128>` | Telegram/微信/Discord 均显示，1–3 s 消失，FIFO |
| **设备音量** | `BD 34 <0-15>` | `09` 回读一致 |
| **自定义动画** | `8B`：先 `8B 00 <总长 LE32>`，再 `8B 01 <总长 LE32> <块号 LE16> <≤256B>` | 用户目视确认；格式见 §5 |
| **A2DP 推流** | PipeWire sink `bluez_output.<MAC>.1` | 用户听到提示音；屏显音量 |

### 📚 公开资料记载可用、本机未试（有副作用）

- `72` 工具视图：`01 [on][red LE16][blue LE16]` 记分板、`02` 噪音计、`00` 秒表、`03` 倒计时（秒表/倒计时**会响**）
- `A0 01 <game_id>` 进游戏，`A0 00 00` 退出；JSON `Lyric/Enter` 宇航员屏保；`Photo/Enter` 相册
- `8F` 相册上传（Photo/NewAlbum + Photo/LocalAddToAlbum + 12 字节头 + 256 B 分块，WebP/JPEG）
- `WhiteNoise/Set {OnOff,Time,EndStatus,Volume[8]}` 会出声

### ❌ 不可用 / 别碰

- sleep 系列 `40` `A3` `A4` `AD` `AE` → 设备卡到断电重启
- `3C` 自定义通知图标 → 设备重启
- `45` `74` `44` 等 16×16 老款 opcode → 静默；原始 `32` 不是绝对亮度
- `Danmaku/SendBlueText` 歌词文字 → 静默（歌词推送协议未打通）
- 切换预设表盘需要 Divoom 云签发的 FileId

## 5. 动画（0x8B）格式

```
blob = 23 <帧数> <间隔ms BE16> 08 0A        # 08 0A = 格子数 → 160×128；写 80 A0 会黑屏
每帧 = 01 <jpeg长 BE32> <基线 JPEG 160×128>
信封 ACK：01 07 00 04 8B 55 00 01 … ；分块 ≤256 B，每块一个信封，约 20 ms 间隔
实测：8 帧 46 KB → 181 块 28.7 s；单帧 7 KB → 30 块 4.8 s；画面持续显示直到下一次推送
```
图像先按比例缩到 160×128 内再居中贴到黑底（`minitoo.images_to_jpegs`）。正方形 logo 想保留四个圆角就别裁，让它两侧留黑边。

## 6. 文件

- `scripts/minitoo.py` — 库 + CLI（discover/info/listen/brightness/screen/notify/json/raw/animate，`--spp`）
- `scripts/a2dp_play.sh` — 无桌面 Linux 上一键：起 PipeWire/WirePlumber → 挂 BLE → 连 A2DP → pw-cat 播放
- `scripts/make_chime.py` — stdlib 生成双音提示音 WAV
- `scripts/gatt_dump.py` — 枚举任意 BLE 设备的 GATT 表
- `scripts/make_sample_frames.py` — 生成 3 帧测试图
- `scripts/wireplumber-systemwide.conf` — 无桌面环境的 WirePlumber 配置片段
