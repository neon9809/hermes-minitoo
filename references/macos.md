# macOS 适配（真机验证：macOS 26 + BCM4378 控制器 + 音箱固件 2.4.0）

BLE 控制面在 macOS 上原样可用（bleak 走 CoreBluetooth，`scripts/minitoo.py` 不改）。变的是三件事：**地址、权限、音频**。Linux 专属的 `--spp`、`a2dp_play.sh`、PipeWire/WirePlumber 全部不用。

## 1. 环境

- 在 skill 目录建独立 venv，别装进 Hermes 自己的 venv（升级会换环境目录，装进去的包会丢）：
  `uv venv --python <3.11+> .venv && uv pip install --python .venv/bin/python bleak pillow sounddevice numpy`
  （`sounddevice` + `numpy` 只为放音频；`bleak` 在 macOS 会自动拉 pyobjc-core / corebluetooth / libdispatch。）
- `brew install blueutil switchaudio-osx`：blueutil 做经典蓝牙配对/连接，SwitchAudioSource 把系统默认输出切回去。
- macOS 没有 `timeout` 命令（coreutils 的 `gtimeout` 才有）；限时靠命令自带的时长参数。
- 系统 `/usr/bin/python3` 版本太旧，不用。

## 2. 权限：第一次调用会静默挂起，不是报错

CoreBluetooth / IOBluetooth 的第一次调用（bleak 扫描、`blueutil --paired` 都算）**无限期阻塞**，直到系统的「蓝牙」权限弹窗被点掉。
弹窗署名是**网关树的责任进程**：LaunchAgent 经 osascript 拉起网关，所以显示为 `osascript`，而不是 Hermes 或 python。

- 判定：`log show --last 3m --predicate 'subprocess == "tccd"' | grep AUTHREQ_PROMPTING` 看到 `service=kTCCServiceBluetoothAlways` 就是在等授权；同时 bluetoothd 日志里有 `managed-python-central` 的 XPC check-in。
- 解法：让用户点「允许」，或 系统设置 → 隐私与安全性 → 蓝牙 打开对应条目；授权一次后网关树内所有进程继承，之后不要再往这个方向怀疑。
- 被挂起的那次扫描结果不可信（可能在授权瞬间结束扫描、报找不到设备），授权后重新跑一次。

## 3. 地址：UUID，不是 MAC

- `discover` 打印的是 CoreBluetooth 外设 UUID（形如 `XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX`），`--mac` / `MINITOO_MAC` 在 macOS 传它。
- 经典蓝牙 MAC 用 `blueutil --inquiry 10` 看（名字 `Divoom …-Audio`；blueutil 接受 `xx:xx:…` / `xx-xx-…` / 裸十六进制三种写法，也接受设备名）。
- UUID 由设备 MAC 派生，同一台音箱在同一台 Mac 上稳定；换 Mac 会变，所以 `discover` 兜底。

## 4. A2DP 配对：connect 两次才起

```
blueutil --pair <MAC>                      # Just Works，无需 PIN，exit 0 即成功
blueutil --connect <MAC>                   # 第一次只挂 ACL + AVRCP，没有 A2DP
blueutil --disconnect <MAC>; sleep 2; blueutil --connect <MAC>   # 再连一次 A2DP 才起
system_profiler SPBluetoothDataType | grep -A8 -i divoom      # Services 要含 A2DP
```

（`scripts/pair_macos.sh [MAC]` 把下面这套——含自动找地址、切回默认输出、钉音量——一次做完。）

- 判定标准：`Services: 0x… < HFP AVRCP A2DP HID ACL >`，且 `system_profiler SPAudioDataType` 列出该设备（输出 2 声道 44100 Hz）。只看到 `< AVRCP ACL >` 就是没起来；bluetoothd 日志此时有 `No audio device was found for a2dpHandle 0`。
- macOS 不需要 Linux 那套「先挂 BLE 再连 A2DP」；BLE 控制通道和 A2DP 可以同时在线，BLE 脚本连上/断开不影响 A2DP。
- 连接状态用 `blueutil --is-connected <MAC>`；blueutil 没有 `--is-paired`，配对列表看 `--paired`。

## 5. 音频：CoreAudio，不动系统默认设备

- 配对/连接后 macOS 会把音箱设成**默认输出 + 系统输出**，系统提示音和音乐会全部跑到音箱上。切回内置扬声器：
  `SwitchAudioSource -t output -s "<设备名>"; SwitchAudioSource -t system -s "<设备名>"`（设备名用 `SwitchAudioSource -a` 查；`pair_macos.sh` 会自动切回）。
- 放提示音不走默认设备，用 sounddevice 直接指定 A2DP sink。蓝牙链路有启动延迟：先空转 ~0.8 s 再写数据，否则开头被吃掉。

```python
import sounddevice as sd, wave, numpy as np, time
devs = sd.query_devices()
idx = next(i for i, d in enumerate(devs) if "Divoom" in d["name"] and d["max_output_channels"] >= 2)
with wave.open("chime.wav") as w:
    sr = w.getframerate(); data = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
s = sd.OutputStream(device=idx, samplerate=sr, channels=1, dtype="int16")
s.start(); time.sleep(0.8); s.write(data.reshape(-1, 1)); time.sleep(0.3); s.stop(); s.close()
```

- 同名设备有两个条目（HFP 的 1 声道输入 16 kHz、A2DP 的 2 声道输出 44.1 kHz），按声道数选，别按名字取第一个。
- 音量的真正来源是 **CoreAudio 的每设备音量**：A2DP 流一打开，macOS 就把那个记忆音量经 AVRCP 绝对音量写到音箱，覆盖协议 `BD 34`。钉住它用 `scripts/ca_volume.py Divoom 0.2`（= 3/15）。
- **A2DP 出声时若 BLE 还连着，音箱 BLE 串口会挂死**（无 ACK、只能断电重启）；放音前先断 BLE，放完再连。细节见 `status-display.md`。

## 6. 时序参考

- BLE 连接：刚配对完的第一次可能 ~20 s，之后 ~2–4 s；脚本超时按 30 s 留。
- 0x8B 动画：8 帧 46 KB → 181 块约 15 s；单帧 7 KB → 28 块。
