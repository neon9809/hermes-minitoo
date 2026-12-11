# Hermes 状态窗口：MiniToo 当 Hermes 的显示屏 + 提示音（macOS）

设计目标：人不在屏幕前（锁屏 / 离开 / 远程桌面）时，一眼一耳知道 Hermes 在干什么。**屏幕只写状态词，不写任务内容**（设计约定：路过的人不该看到任务细节）。

## 状态与呈现

屏幕分两层：**大字号状态词**（只写状态，不写任务内容）+ **底部任务队列条**（每个活跃任务一个圆点：蓝=工作中、橙=需要你、灰=未回答；亮=当前这张卡代表的任务；右侧 `N 任务`）。

| 状态 | 触发（Hermes 事件） | 屏幕 | 声音（macOS 系统音） |
| --- | --- | --- | --- |
| 空闲 | 默认；完成卡 60 s 后回落 | 时钟卡：`18:24` / `周二 · 12月8日`，每分钟重推 | — |
| 工作中 | `pre_llm_call`（忽略带 `parent_session_id` 的子代理轮次） | 单帧「正在思考」，满 60 s 转「正在工作」；底部队列条 | — |
| 需要你 | `on_human_input_request`（clarify / approval / sudo） | 橙卡「需要你」+「等你回答 / 等你审批 / 需要密码」 | **Ping**，10 s 后再响一次 |
| 未回答 | `on_human_input_resolved` outcome=`timed_out` | 橙卡「未回答 / 问题超时」 | — |
| 已完成 | `post_llm_call`（或 `on_session_end` completed 兜底） | 绿卡「已完成 / 用时 N」 | **Glass** |
| 已中断 / 出错 | `on_session_end` interrupted / failed；`agent_loop_stopped` | 红卡「已中断」或「出错 / 可继续对话」 | **Basso** |
| 长任务 | 工作中每满 10 分钟 | 紫卡「仍在工作 / 已 N 分钟」8 s，然后回状态卡 | — |
| 插播 | `minitoo.py say '已发邮件'` | 自定义文字卡（≤ 3 行 × 8 字） | — |

**多任务并发**（2026-12-09 定稿）：
- 队列 = 正在工作 / 需要你 / 未回答的会话；底部条始终显示总数与各自状态。
- 屏幕按**不同状态**出卡（两个都在「正在思考」只占一张卡，避免无意义的反复推图）；有多张不同状态的卡时**每 5 s 轮播**（`rotation_s`），「需要你」排第一。
- **卡片去重按最终 JPEG 的 md5 当 key**（不是状态词）：底部队列条变了（任务完成/加入）但状态词没变时也必须重推，否则会看到「任务数停在旧值」；反之两张完全相同的卡绝不重复上传。
- 某会话结束时，若还有别的会话在跑，它的「已完成/出错」卡**闪 10 s**（`flash_s`）再回到轮播；没有别的会话在跑就按 60 s 常规停留。
- 2 s 内结束的多个会话只响一次提示音（`chime_coalesce_s`）——**只合并同一种声音**：同一瞬间「需要你」和「已完成」是两种声音，都要播；连续多个「已完成」才合成一声。
- 只收到 `pre_llm_call`、之后再也没有事件的会话 6 小时后自动忽略（`session_idle_prune_h`，客户端崩溃留下的僵尸）。
- 免打扰（默认 23:00–08:00）：不响、亮度 0 + 熄屏；早 08:00 亮屏 + 亮度 60 + 重推当前状态。

## 架构

```
Hermes ──hooks.outbound (POST 127.0.0.1:8765/hermes-events, 后台线程, 不占热路径)──┐
minitoo.py say / event ──POST /say, /hermes-events─────────────────────────────┤
                                                                                ▼
                                        minitoo_status.py（LaunchAgent io.github.neon9809.minitoo-status）
                                          ├─ BLE 长连接（bleak/CoreBluetooth）→ 0x8B 推 JPEG
                                          ├─ A2DP（sounddevice 绑定音箱设备）→ 系统提示音
                                          ├─ 状态机 + 定时器（免打扰 / 时钟 / 长任务 / 重复响铃）
                                          └─ HTTP 127.0.0.1:8765：/hermes-events /say /state /health
```

- **用 `hooks.outbound` 而不是 shell hooks**：它就是为「turn 结束 → 推给 dashboard」预留的接口，事件齐全、无授权弹窗、后台线程投递（守护进程挂了也不拖慢对话）。代价：网关只在启动时读该配置，**改完要 `hermes gateway restart`**（会话内重启会被 guard 拦）。
- **守护进程经 osascript 启动**（照抄 Hermes 网关的 LaunchAgent 写法）：macOS 按责任进程记蓝牙授权，`/usr/bin/osascript` 已有授权，子进程继承，不会再弹窗。
- **放音时先释放 BLE**（`audio.ble_offline: true`）：固件 2.4.0 在 A2DP 出声且 BLE 中央已连接时，BLE 串口会挂死（心跳停、所有命令无 ACK），只能断电恢复。守护进程的顺序是：先把本次事件的卡片推上屏 → 等上传完 → 断 BLE → 放音 → 等 15 s 再重连（放音结束 ~2 s 内重连会挂死）→ 面板保留那帧，不重推。所以「需要你」/「已完成」的提示音比卡片晚 3–4 s，BLE 回来后大约 10–15 s。
- macOS 下收不到设备心跳：CoreBluetooth 静听 20 s 零帧，只有发命令才有回应（`references/macos.md`）。守护进程的链路存活检查改成每 10 s 发一次 GET 音量（`09`）等 ACK，连续无 ACK 才重连。

## 安装（macOS）

```bash
git clone https://github.com/neon9809/hermes-minitoo ~/.hermes/skills/smart-home/divoom-minitoo   # 路径随意，装进 skills/ 可让 Hermes 当 skill 用
cd ~/.hermes/skills/smart-home/divoom-minitoo && ./install.sh
```

`install.sh` 做的事（每步都可手动做，脚本里有注释）：

```bash
S=./scripts
uv venv --python /opt/homebrew/bin/python3.11 .venv            # 或任一 ≥3.10；没有 uv 就 python3 -m venv
uv pip install --python .venv/bin/python bleak pillow numpy sounddevice
brew install blueutil switchaudio-osx
$S/pair_macos.sh                                   # 首次：配对 + A2DP + 恢复默认输出 + 钉音量 3/15（会触发系统蓝牙授权弹窗，点允许）
.venv/bin/python $S/minitoo.py discover            # 打印 CoreBluetooth UUID → 写进 ~/.hermes/minitoo-status.json（install.sh 自动填）
.venv/bin/python $S/minitoo_status.py              # 前台试跑；另开终端 minitoo.py event pre_llm_call
# ↓ 这两条在 Hermes 会话里会被 guard 拦（launchctl bootstrap / gateway 自重启），要在自己的终端跑——install.sh 就是从终端跑的：
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/io.github.neon9809.minitoo-status.plist
hermes config set hooks.outbound '[{"name":"minitoo-status","url":"http://127.0.0.1:8765/hermes-events","events":["pre_llm_call","post_llm_call","on_human_input_request","on_human_input_resolved","on_session_end","agent_loop_stopped"],"timeout":3}]'
hermes gateway restart                             # 网关只在启动时读 hooks.outbound
.venv/bin/python $S/minitoo.py status              # 验证：BLE connected · shown=idle:HH:MM
```

升级：`git pull && launchctl kickstart -k gui/$(id -u)/io.github.neon9809.minitoo-status`。
卸载：`launchctl bootout gui/$(id -u)/io.github.neon9809.minitoo-status`，删 plist，`hermes config set hooks.outbound '[]'`。

配置文件 `~/.hermes/minitoo-status.json`（模板 `minitoo-status.example.json`，缺省值在 `minitoo_status.py::DEFAULT_CONFIG`）：音量 `volume.device`（0–15）、免打扰 `quiet_hours`、亮度、铃声、轮播间隔 `rotation_s`、插播卡停留 `done_linger_s`、编辑项见文件注释。
日志 `~/.hermes/logs/minitoo-status.log`（launchd 早期输出在同目录 `*.launchd.log`）。

## 外部播放器（ncm-cli / mpv）共存（0.1.8）

音箱同时被网易云 `ncm-cli`（mpv 后端）用来放歌时，**不能**用放提示音那套「断 BLE → 放 → 15 s 后重连」——音乐一放几分钟。0.1.8 加了 **music hold**：

- **自动**（默认开，`music.auto_hold`）：`music_watcher` 每秒 `pgrep -x mpv`；发现播放器进程 → `hold("auto", True)`：等当前上传收尾后释放 BLE 并一直保持；播放器退出 → 15 s 宽限（`release_grace_s`）后恢复 BLE 并强制重推当前卡片。
- **手动**：`POST /music/hold {"on": true|false}` 或 `minitoo.py music on|off`；播放器不是 mpv 时用（`music.player_process` 可改）。
- **提示音照常叠加**：hold 期间 `_chime` 走 `audio.play(name, music=True)`——**不动 CoreAudio 设备音量**（那会覆盖 mpv 的音量）、跳过 0.8 s 蓝牙起流等待、用采样增益（`music.chime_gain`，默认 2.5）保证听得见；CoreAudio 把我们的流和 mpv 的流混在同一个 sink 上。实测日志：`played attention on device Divoom MiniToo-Audio (over music)`。
- 面板：hold 期间**屏幕停在最后一帧**（固件限制，不是 bug），期间的状态卡在恢复后一次性补上；`/state` 多出 `holds`、`player_running`、`player_process`。
- `Speaker.suspend()` 是计数器，hold 期间只取一次（`_held`），否则 on/off/on/off 快速切换会漏计数、链路再也回不来。

配置（`~/.hermes/minitoo-status.json`，缺省即下值）：

```json
"music": {"auto_hold": true, "player_process": "mpv", "release_grace_s": 15.0, "chime_gain": 2.5}
```

验证（真机）：`minitoo.py music on` → `/state` 的 `holds:["manual"]`、日志 `music hold on … BLE link released for audio`；此时 `minitoo.py event on_human_input_request --extra '{"kind":"clarify"}'` → 日志 `played attention … (over music)` 且无 `BLE link down`；`music off` → 15 s 后 `BLE connected` + `shown idle:HH:MM`。

## macOS 专有坑（全部真机踩出）

1. **蓝牙授权弹窗署名是 osascript**：Hermes 网关树里的所有进程（含本守护进程）都归它；系统设置 → 隐私与安全性 → 蓝牙 里给 osascript 打开即可。授权前 bleak 会无限等待（不像 Linux 直接报错）。
2. **CoreBluetooth 不给 MAC**：`discover` 打印的是 UUID，`--mac` 要传它；`blueutil` 用真实 MAC 或设备名（`blueutil --inquiry 10` 可查）。
3. **配对后第一次 connect 只起 ACL/AVRCP**：`system_profiler` 的 Services 里没有 A2DP，bluetoothd 日志 `No audio device was found for a2dpHandle 0`；`blueutil --disconnect` 再 `--connect` 一次即出 A2DP。之后的重连不需要。
4. **macOS 会把新配对的音箱设为默认输出**：`pair_macos.sh` 记住原默认并在配对后切回；守护进程始终按设备名绑定流，不碰默认输出。
5. **音量的真正来源是 CoreAudio 的每设备音量**：A2DP 流一打开，macOS 就把那个记忆音量经 AVRCP 绝对音量写到音箱，覆盖协议 `BD 34`。`ca_volume.py Divoom 0.2`（= 3/15）才是能钉住的操作，守护进程每次放音前都会重设。
6. **A2DP 出声 + BLE 已连接 ⇒ 音箱 BLE 串口挂死**（见上）。**断连后 1–2 s 内立刻重连也会**（守护进程被 kill 后瞬间重启时复现），**放音结束后 ~2 s 内重连同样会**（成功的周期都在 10 s 以上）——普通断连等 5 s、放音后等 15 s 再连；连续 3 次「连上但无 ACK」即判定挂死，日志报错并每 5 分钟重试，直到音箱断电重启。
7. 远程桌面（屏幕共享/VNC）不影响：只传画面、不碰蓝牙；音频流绑定到音箱设备而非默认输出。真正的断链原因是音箱电池模式自动关机或 Mac 睡眠——放音前 `ensure_device()` 会按需重连 A2DP。
8. `timeout` 命令在 macOS 上不存在（没有 coreutils），脚本里别用。
9. 固件在收 0x8B 图期间会在当前画面上叠一个自带的沙漏转圈，图案改不了；状态卡都是单帧（约 4 KB、1 s 上屏），所以沙漏只闪一下。
10. **不要中途取消一次已开始的 0x8B 上传**（分块传输被打断后固件可能挂死）：守护进程只在开传前判断「这张卡是否已被更新请求取代」，传起来就传完。
11. **守护进程重启要能干净退出**：`launchctl kickstart -k` 是「先起新进程、旧进程还在收尾」——旧进程退出时必须先关监听端口再等上传完成（否则新进程 bind 报 `Address already in use` 崩溃、30 s 节流重试），新进程启动时端口被占要重试 ~25 s；`serve_forever` 跑在守护线程里，别放默认执行器（`asyncio.run()` 收尾会一直等执行器线程，进程永不退出，SIGTERM 也救不回）。验证：连续两次 `kickstart -k`，第二次日志里应直接 `listening` 且 `pgrep -f minitoo_status.py` 只有一个 python 进程。

## 验证清单（真机全部通过）

- `python3 $S/minitoo.py status` → `BLE connected · shown=idle:HH:MM`；音箱显示时钟。
- `event pre_llm_call` → 1–2 s 内「正在思考」单帧卡上屏（满 60 s 转「正在工作」），底部队列条随任务数变化立即重推；`event on_human_input_request --extra '{"kind":"clarify"}'` → 「需要你」上屏，3 s 后 Ping，10 s 后再响一次；有别的任务在跑时两张卡每 5 s 轮播；`event on_human_input_resolved --extra '{"outcome":"answered"}'` → 「正在思考」回来；`event post_llm_call` → 「已完成」上屏，3 s 后 Glass。
- 日志里每次放音都是 `shown <卡>` → `BLE link released for audio` → `played … on device Divoom MiniToo-Audio` → `BLE connected`，之后无重复推送。
- 免打扰：日志 `quiet hours start → brightness 0` 后事件不响不推；到点 `quiet hours end → brightness 60` 并重推当前状态。
- BLE 存活：无操作时每 10 s 一次 `09` 探测，无 ACK 则 `BLE link down` 重连。
