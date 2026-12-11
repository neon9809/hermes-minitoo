# 服务中枢（service hub，0.1.9+）

音箱守护进程（minitoo_status.py，`127.0.0.1:8765`）除了状态屏，还是一个**服务注册中心 + 看门狗**：
其他技能的长驻服务在这里注册一条，之后由它负责开机拉起、崩溃自动恢复、启停控制。
装一个新服务 = `POST /services/register` 一次，不用自己写 LaunchAgent。

## 注册表

`~/.hermes/minitoo-services.json`（守护进程启动时读，注册/删除时写，原子替换）：

```json
{
  "version": 1,
  "services": {
    "ncm-web": {
      "cmd": ["/usr/bin/python3", "/path/to/scripts/ncm-web.py"],
      "health": "http://127.0.0.1:8766/api/state",
      "port": 8766,
      "autostart": true,
      "url": "http://<LAN-IP>:8766/",
      "note": "网易云音乐网页端 + API"
    }
  }
}
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `cmd` | ✓ | 启动命令（字符串数组）。**进程识别按 `cmd` 最后一个元素**（一般是脚本路径） |
| `health` | 建议 | HTTP 健康检查 URL（2xx/3xx = 活着）。也是「别人手动起的实例」的识别方式，避免双开 |
| `port` | 建议 | 没由守护进程拉起的实例，`stop` 时按端口 `lsof` 找 pid |
| `autostart` | | 开机自启 + 崩溃自动拉起（默认 true） |
| `cwd` | | 工作目录（默认 `~/.hermes`） |
| `url` / `note` | | 展示用 |

## HTTP 接口（仅本机回环）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/services` | 列表（状态为看门狗缓存，滞后 ≤ `check_s`；本接口自身不发起任何探测） |
| GET | `/state` | 状态（新增 `services` 字段） |
| POST | `/services/register` | 注册/更新，body 即上表字段 + `name` |
| POST | `/services/<name>/start` | 启动（已运行则幂等返回） |
| POST | `/services/<name>/stop` | 停止（SIGTERM 进程组 → 8 s 后 SIGKILL） |
| POST | `/services/<name>/restart` | 先 stop 再 start |
| DELETE | `/services/<name>` | 删除注册（运行中会拒绝） |

`start` 会等健康检查通过（≤10 s）才返回；没配 `health` 的条目只要进程活着就算成功。
日志在 `~/.hermes/logs/services/<name>.log`。

CLI：`python scripts/minitoo.py services`（列表）、`--start/--stop/--restart <name>`。

## 看门狗行为

- 守护进程启动 ~10 s 后开始巡检（`services.check_s`，默认 10 s）；`autostart` 且不健康 → 拉起。
  这同时覆盖开机场景：**LaunchAgent 起守护进程，守护进程起服务**，服务自己不用再配 agent。
- 每服务每小时最多自动拉起 `max_restarts_h`（默认 6）次，超了就熔断并记 error 日志，等下个小时窗口或手动 start——防止把崩溃循环放大。
- 由守护进程拉起的进程是 detached（独立会话），守护进程重启它们不受影响；重启后靠 health URL 重新识别，**不会双开**。

## 安全

- 启停接口 = 在这台机器上执行任意 `cmd`。守护进程默认只绑 `127.0.0.1`，够用。
- 若把 `listen.host` 改成非回环地址，`/services/*` 的写操作默认拒绝（403），
  除非显式配置 `services.allow_remote: true` —— 不建议。
- `services.supervise: false` 可整体关掉看门狗（注册表保留，仅不自动拉起）。

## 测试改动（禁止起第二个守护进程实例）

两个 `minitoo_status.py` 实例会抢音箱的 BLE 中央角色，正好触发固件「A2DP/BLE 挂死」的死法——验证改动的唯一安全方式是离线脚本：进程内 `import minitoo_status`，直接实例化 `Services`（临时注册表，`cmd` 用 `/bin/sleep 61` 这类假服务）和 `make_handler`（假 status 的 SimpleNamespace + 临时端口），把注册/启停/熔断预算/HTTP 路由全部过一遍；BLE 相关不碰。

macOS 细节：`lsof` 在 `/usr/sbin` 不在 `/usr/bin`；「别人的实例按端口 stop」用真实子进程测——别拿测试进程自己当假服务，那会变成杀自己。

## 注册一个服务的最小示例

```bash
curl -s -X POST http://127.0.0.1:8765/services/register \
  -H 'Content-Type: application/json' -d '{
    "name": "my-service",
    "cmd": ["/usr/bin/python3", "/path/to/server.py"],
    "health": "http://127.0.0.1:9000/health",
    "port": 9000,
    "autostart": true,
    "url": "http://127.0.0.1:9000/"
  }'
```
