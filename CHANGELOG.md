# Changelog

## 0.1.10

### 修复
- **服务中枢互相探测死锁（0.1.9 回归）**：`/state`、`/services` 每次都做健康检查，而 ncm-web 的 `/api/state` 每 2 s 又反过来探我们的 `/state`——递归成环，HTTP 线程无限叠层，守护进程的这两个接口永久挂起。现在健康检查只由看门狗线程执行并写缓存（`services.check_s` 周期），`/state`、`/services` 只读缓存、零网络调用；代价是服务状态最长滞后一个巡检周期。

## 0.1.9

### 新增
- **服务中枢**：守护进程兼任服务注册中心 + 看门狗。其他技能的长驻服务 `POST /services/register` 注册一条（`cmd` + `health` + 可选 `port`/`autostart`），之后由守护进程负责开机拉起、崩溃自动恢复（每服务每小时预算内）、启停控制。注册表 `~/.hermes/minitoo-services.json`，接口与行为详见 `references/service-hub.md`。
- HTTP：`GET /services`、`POST /services/register`、`POST /services/<name>/start|stop|restart`、`DELETE /services/<name>`；`/state` 增加 `services`。
- CLI：`minitoo.py services`（列表）与 `--start/--stop/--restart <name>`。

### 行为
- 拉起的进程是 detached（独立会话），守护进程重启它们不受影响；重启后靠 `health` URL 重新识别已在跑的实例，不会双开。
- 看门狗熔断：单服务每小时自动拉起超过 `services.max_restarts_h`（默认 6）次即熔断，手动 start 不受限。
- `stop` 对不是自己拉起的实例按 `port` 用 `lsof` 定位 pid。
- 安全：`/services` 的启停是「在这台机器上执行任意命令」，默认仅回环可用；守护进程绑非回环地址时写操作拒绝（403），除非显式 `services.allow_remote: true`。

### 修复
- 服务启动命令的二进制不存在时（`OSError`）也归一为可读错误，且单个坏条目不再中断整轮巡检。

## 0.1.8

### 新增
- 外部播放器共存（music hold）：音箱同时被 `ncm-cli`（mpv 后端）用来放歌时，守护进程每秒 `pgrep -x mpv`，播放器在线就释放并保持 BLE 断开、退出后 15 s 恢复并强制重推卡片。固件 2.4.0 在 A2DP 出声且 BLE 中央连着时 BLE 串口会挂死，以前只能停掉守护进程。
- 手动接口 `POST /music/hold {"on": true|false}` 与 `minitoo.py music on|off`；`/state` 增加 `holds` / `player_running` / `player_process`。
- 放歌期间的提示音叠在音乐上出：不动 CoreAudio 设备音量（否则覆盖 mpv 的音量）、跳过蓝牙起流等待、改用采样增益（`music.chime_gain`）。

### 说明
- 放歌期间音箱屏幕停在最后一帧（固件限制），期间的状态卡在 BLE 恢复后一次性补上。
- 配置项 `music`（`auto_hold` / `player_process` / `release_grace_s` / `chime_gain`）缺省即生效，无需改配置文件。

## 0.1.7

### 修复
- `launchctl kickstart -k` 会先起新进程、旧进程还在等上传收尾，导致新进程绑定 8765 失败崩溃：退出时先释放端口再等上传；启动时端口被占也会重试最多 25 s。

## 0.1.6

### 修复
- 卡片去重键改为按最终像素取 md5：任务数/状态点变化（底部队列条变了）时即使状态词没变也会重新推图，之前会出现「任务已经结束但底部队列条还显示旧数量」。

## 0.1.5

### 修复
- SIGTERM/`launchctl kickstart -k` 后进程不退出的问题：HTTP 服务线程原先跑在默认执行器里，`asyncio.run()` 收尾会一直等它；改为守护线程并在退出时 `httpd.shutdown()`，上传等待也加了 15 s 上限。
- 提示音合并只针对同一种声音：2 s 内「需要你」和「已完成」先后到达时两种声音都会播，只有连续多个「已完成」才合并成一声。

## 0.1.4

### 新增
- 底部任务队列条：每个活跃任务一个圆点（蓝 = 工作中、橙 = 需要你、灰 = 未回答），亮 = 当前卡片代表的任务，右侧 `N 任务`。
- 多任务：按不同状态出卡，每 5 s 轮播（`rotation_s`，「需要你」优先）；先结束的任务闪 10 s 结果卡（`flash_s`）再回轮播；2 s 内多个完成只响一次（`chime_coalesce_s`）；僵尸会话 6 h 后自动忽略（`session_idle_prune_h`）。

### 变更
- 去掉赫尔墨斯像素动画与「正在思考/正在工作」的圆点转圈：工作状态改为单帧大字卡（约 4 KB、1 s 上屏），沙漏闪烁随之消失。

### 修复
- 不再中途取消已开始的 0x8B 上传（分块传输被打断可能让固件挂死）；SIGTERM 时等当前上传完成再退出，`launchctl kickstart -k` 升级不再有半截传输。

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
