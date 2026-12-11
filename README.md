# hermes-minitoo

把 [Divoom MiniToo（点音）](https://divoom.com/products/minitoo)蓝牙音箱变成 [Hermes Agent](https://github.com/NousResearch/hermes-agent) 的**状态显示屏 + 提示音**：音箱上一眼看出 Hermes 是在思考、等你确认、已完成还是出了错，耳朵能听到完成/提醒/出错三种提示音。顺带附一套不依赖点音 App、不碰 Divoom 云的 MiniToo 蓝牙协议库（Linux / macOS 同一套代码）。

> 不用官方 App、不用账号、不刷固件——纯协议层（BLE GATT / 经典 SPP / A2DP），所有结论都在真机（固件 2.4.0）上验证过。

![状态卡一览](docs/cards.png)

## 功能特性

- **状态窗口**（macOS 守护进程）：大字号状态词（「正在思考」「正在工作」「需要你」「已完成」「已中断/出错」）+ 底部任务队列条（每个活跃任务一个圆点、总数一眼可读）；多个任务状态不同时每 5 s 轮播，某任务先结束会闪一张结果卡再回到轮播；屏幕不写任务内容
- **提示音**：复用 macOS 系统声音（Glass / Ping / Basso）经 A2DP 只打到音箱，**不改 Mac 的默认输出设备**；音量钉在 3/15，23:00–08:00 免打扰（不响 + 熄屏）
- **接入 Hermes**：走 `hooks.outbound`（为「turn 结束 → 推给外部看板」预留的接口），后台线程投递、不占对话热路径、无授权弹窗；子代理轮次自动忽略
- **协议库**：`discover / info / listen / brightness / screen / notify / json / raw / animate`，亮度精确控制、24 种图标通知、160×128 自定义动画，Linux（BlueZ）与 macOS（CoreBluetooth）通用
- **一键安装**：`./install.sh` 建 venv、装 Homebrew 工具、配对 A2DP、写配置、装 LaunchAgent、接 Hermes hook，全部幂等；升级 `git pull` 后重跑即可
- **和放歌共存**：音箱同时被 `ncm-cli`（mpv 后端）用来放歌时自动让路——检测到播放器进程就释放 BLE、退出 15 s 后恢复，期间提示音照常叠在音乐上出（0.1.8）

## 它长什么样

| 状态 | 屏幕 | 声音 |
| --- | --- | --- |
| 空闲 | 时钟 `18:24 / 周二 · 12月8日`，每分钟刷新 | — |
| 工作中 | 「正在思考」，满 60 s 转「正在工作」；底部条显示 `N 任务` 与各任务状态 | — |
| 需要你（clarify / 审批 / sudo） | 橙卡「需要你 · 等你回答 / 等你审批 / 需要密码」 | Ping，10 s 后再响一次 |
| 已完成 | 绿卡「已完成 · 用时 N」，60 s 后回时钟 | Glass |
| 已中断 / 出错 | 红卡「已中断」/「出错」 | Basso |
| 长任务 | 「仍在工作 · 已 N 分钟」每 10 分钟 | — |

完整状态机、设计取舍与验证清单见 [`references/status-display.md`](references/status-display.md)。

## 快速开始（macOS）

要求：macOS（在 26 上验证）、Python ≥ 3.10、Homebrew、一台 Divoom MiniToo（建议插电，电池模式会自动关机）。Hermes 本体可选——没有它就是一块用 `minitoo.py` 手动驱动的像素屏。

```bash
git clone https://github.com/neon9809/hermes-minitoo
cd hermes-minitoo && ./install.sh
hermes gateway restart      # 网关只在启动时读 hooks.outbound
```

安装过程会弹一次系统「蓝牙」授权（调用会一直等到你点允许）和一次 A2DP 配对；装完给 Hermes 发条消息，音箱就该显示「正在思考」，回复结束响一声 Glass。日常：

```bash
scripts/minitoo.py status                 # 守护进程现在显示什么
scripts/minitoo.py say "已发邮件"           # 手动插播一张状态卡
launchctl kickstart -k gui/$(id -u)/io.github.neon9809.minitoo-status   # 改完配置重启
```

配置在 `~/.hermes/minitoo-status.json`（模板 [`minitoo-status.example.json`](minitoo-status.example.json)）：音量、免打扰时段、亮度、三种铃声、各卡片停留时长、多任务轮播间隔 `rotation_s`、结果卡闪现时长 `flash_s`。

### 当作 Hermes skill 用

把仓库放进 `~/.hermes/skills/<分类>/`，Hermes 就会在你提到 Divoom / MiniToo 时加载 `SKILL.md`，自己完成发现、配对、推图。

## 协议库用法

```bash
P=.venv/bin/python; S=./scripts
$P $S/minitoo.py discover                       # 找音箱（BLE 广播名 Divoom…-App；macOS 打印 UUID）
$P $S/minitoo.py info                           # 只读查询：音量 / 模式 / 亮度 / 存储 / 白噪音
$P $S/minitoo.py brightness 30                  # 亮度 0-100，回读确认
$P $S/minitoo.py notify wechat '你好'            # 24 种图标之一 + ≤128 B 文字
$P $S/minitoo.py animate --speed 150 a.png b.png c.png   # 160×128 JPEG 动画
```

```python
import asyncio, sys; sys.path.insert(0, "scripts")
from minitoo import MiniToo, ICONS
async def main():
    async with MiniToo("<uuid or mac>") as d:
        await d.notify(ICONS["telegram"], "DONE")
asyncio.run(main())
```

帧格式、命令矩阵（哪些 opcode 真机验证过、哪些会让设备重启）见 [`references/protocol.md`](references/protocol.md)；macOS 上的地址、权限、A2DP 差异见 [`references/macos.md`](references/macos.md)。Linux 上 A2DP 推音频用 `scripts/a2dp_play.sh`（PipeWire + WirePlumber，无桌面 NAS 可用）。

## 已知限制

- 状态守护进程目前只支持 macOS（blueutil / CoreAudio / 系统声音）；协议库与 Linux A2DP 脚本跨平台
- 固件在收图期间会叠一个自带的沙漏转圈，图案改不了——状态卡都是单帧（约 4 KB、1 s 上屏），沙漏只闪一下
- 固件 2.4.0 在 A2DP 出声且 BLE 已连接时 BLE 串口会挂死（只能断电重启），守护进程放音前会先释放 BLE、放完等 15 s 重连，因此提示音比卡片晚 3–4 s；**别 `kill -9` 守护进程**（上传到一半被打断也会挂死），重启用 `launchctl kickstart -k`
- 一台音箱同时只接一个控制端：手机 App 连着时脚本连不上，反之亦然
- 系统默认输出保持你的 Mac 扬声器；音箱只给 Hermes 用（`pair_macos.sh` 会把配对时被抢走的默认输出切回来）

## 致谢

- [bugzmanov/divoom-minitoo](https://github.com/bugzmanov/divoom-minitoo) — MiniToo 经典 SPP 逆向（FINDINGS.md），opcode 矩阵、0x50 通知、0x8B 动画格式来自这里
- [alikendir0/divoom-ble-web](https://github.com/alikendir0/divoom-ble-web) — BLE 信封 `FE EF AA 55` 与 ISSC 透传服务 UUID
- [Divoom 官方蓝牙协议文档](https://docin.divoom-gz.com/web/)、[ztomer/divoom_control](https://github.com/ztomer/divoom_control)
- [toy/blueutil](https://github.com/toy/blueutil) — macOS 经典蓝牙命令行

## 许可证

[MIT](LICENSE)。与 Divoom 官方无关联；协议来自公开逆向资料与真机验证，仅供个人设备互操作。
