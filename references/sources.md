# 参考资料与来源

- bugzmanov/divoom-minitoo — FINDINGS.md：MiniToo 经典 SPP 逆向（macOS），本 skill 的 opcode 矩阵、0x50 通知、0x8B 动画格式来自这里
  https://github.com/bugzmanov/divoom-minitoo/blob/main/FINDINGS.md
- alikendir0/divoom-ble-web — docs/protocol.md：BLE 信封 `FE EF AA 55`、ISSC 透传服务 UUID（本 skill 验证 MiniToo 同样适用）
  https://github.com/alikendir0/divoom-ble-web/blob/main/docs/protocol.md
- Divoom 官方蓝牙协议文档（93 页，SPP opcode 全表）：https://docin.divoom-gz.com/web/
- ztomer/divoom_control（含 divoom_lib，抓取了官方文档）：https://github.com/ztomer/divoom_control
- futpib/divoom-ditoo-pro-controller（Ditoo Pro，BLE/RFCOMM/USB）：https://github.com/futpib/divoom-ditoo-pro-controller
- RomRider/node-divoom-timebox-evo — PROTOCOL.md（16×16 老款，0x44 图片格式）：https://github.com/RomRider/node-divoom-timebox-evo
- orionparrott/divoom-protocol — Backpack M / TimeBox-Evo-audio（Anyka 方案）：https://github.com/orionparrott/divoom-protocol
- Divoom MiniToo 产品页：https://divoom.com/products/minitoo

本 skill 新增的、公开资料里没有的结论：MiniToo 的 BLE 通道完整可用了（iOS 信封 + 明文帧应答）、JSON 命令在 SPP 上不落地、
原始 0x32 不是绝对亮度、A2DP 需先挂 BLE 再 ConnectProfile、无桌面 NAS 的 WirePlumber 需 main-systemwide。
