# Changelog

## 0.1.3

### 修复
- 放音释放 BLE 后等 15 s 再重连（实测出声结束 ~2 s 内重连同样会挂死；之前成功的周期都在 10 s 以上）；守护进程启动时也保留 5 s 间隔，kill 后立刻重启不再触发挂死。
- 整夜关机场景验证通过：开机后 ≤1 分钟自动重连、A2DP 自动回连、免打扰按时熄屏/亮屏。

## 0.1.2

### 修复
- 挂死判定只累计「连上但无 ACK」；音箱关机/连接超时不算，避免次日开机后被误判为挂死而进入 5 分钟慢重试。

## 0.1.1

### 修复
- 守护进程：断开后至少隔 5 s 再重连（固件在断连后 1–2 s 内被重连会让 BLE 串口挂死）；连续 3 次「连上但无 ACK」判定为音箱 BLE 挂死，日志报错并改为每 5 分钟重试，不再反复冲击。

## 0.1.0 — 首个开源公开发布

内部版本的收敛：BLE 协议库（Linux/BlueZ 上逆向并验证）+ macOS 适配 + Hermes 状态窗口守护进程，合并为首个公开版本。

### 新增
- `scripts/minitoo.py`：Divoom MiniToo 的 BLE 控制库与 CLI——`discover / info / listen / brightness / screen / notify / json / raw / animate`，Linux 与 macOS 同一套代码（`--spp` 仅 Linux）。
- `scripts/minitoo_status.py`：Hermes 状态窗口守护进程——空闲时钟、「正在思考」/赫尔墨斯动画、「需要你」「已完成」「已中断/出错」卡片、macOS 系统提示音走 A2DP、免打扰时段、`hooks.outbound` 事件接入、HTTP 本地接口（`/hermes-events` `/say` `/state`）。
- `scripts/cards.py`：160×128 状态卡渲染（Pillow + Hiragino Sans GB，含 Linux 字体回退）。
- `scripts/ca_volume.py`：纯 ctypes 读写 CoreAudio 每设备输出音量（钉住音箱音量不被 AVRCP 覆盖）。
- `scripts/pair_macos.sh`：终端一键配对 A2DP，处理「第一次 connect 不起 A2DP」「新设备抢默认输出」「音量被覆盖」三个 macOS 坑。
- `install.sh` + `packaging/minitoo-status.plist.tmpl`：venv、Homebrew 工具、配置、LaunchAgent、Hermes `hooks.outbound` 一步安装。
- `references/protocol.md`：真机验证的帧格式与命令矩阵；`references/macos.md`：macOS 适配笔记；`references/status-display.md`：状态窗口设计、安装、坑与验证清单。
