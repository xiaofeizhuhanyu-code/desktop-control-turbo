# Desktop Control Turbo

一个让 AI 助手能够「看见」并「操作」本机 Linux X11 图形桌面的自包含 computer-use（计算机使用）工具包，纯本地运行、零第三方 pip 依赖、开箱可用。

## 简介

这个工具解决的核心问题是：如何让 AI 像人一样看懂屏幕并动手操作 GUI。它把一整套能力打包进一个自包含目录——从高速截屏、屏幕文字识别，到像素级精准点击与丰富手势，再到实时监控与可审计的操作日志，全部通过统一的 JSON 指令 DSL 驱动，可被命令行、本机 HTTP API 或 Python 直接调用。

**典型用途**
- GUI 自动化与 UI 测试：自动填表、点按、滚动、拖拽、开关应用
- 无障碍辅助：按屏幕文字或 2mm 物理网格精确定位，误差可低至 1mm 以内
- AI Agent 的「手和眼」：作为 computer-use 后端接入智能体，实现看屏决策 + 操作执行
- 动态 / 交互式界面（游戏、动画）：用实时监控模式持续跟踪画面变化，基于最新帧决策

**工作流程**：常驻高速截屏（~6ms/帧）→ 按 2mm 物理尺寸切成密集网格（1920×1080 得 143×254 = 36,322 格）→ 中英 OCR 识别屏幕文字 → 按文字 / 格子 / 坐标精准点击，并支持长按、拖拽（折线路径 / 长按后拖动 / 修饰键）、滑动、滚轮、键盘、快捷键、窗口管理。所有动作写入本地 SQLite 审计日志，便于回溯。

**安全与隐私**：纯本地运行，HTTP API 仅绑定 `127.0.0.1`，带令牌与 Host 校验；不提权、不绕过系统安全机制、不屏蔽用户物理输入；鼠标移到屏幕左上角即可 fail-safe 中止自动化动作；每次截屏与操作均落盘可审计。

> 仅适用于你有权限操作的本机 X11 桌面环境，请勿用于他人设备或绕过系统安全机制。

## 性能（Turbo 版，1920×1080）

| 环节 | 原版 | Turbo 版 | 提升 |
|---|---|---|---|
| 截屏 | spectacle 550~820ms | 常驻 ffmpeg x11grab ~6ms | ~100× |
| 网格构建 | 42ms/帧 | 几何缓存，0ms/帧 | — |
| 实时指纹（36,322 格） | 419ms/帧 | 28ms/帧 | ~15× |
| 实时监控帧率 | ~1Hz | ~5~6Hz | ~5× |
| SQLite 动作日志 | 16~35ms/次 | <1ms（WAL + NORMAL） | ~30× |
| CLI 单条动作 | ~440~600ms | `sc` 经预热服务 ~15~30ms | ~20× |
| 完整 `see`（截屏+OCR） | ~1960ms | ~250~480ms | ~5× |

## 环境依赖

- 有 `DISPLAY` 的 Linux X11 环境（XTest 扩展可用）
- `ffmpeg`（x11grab，默认）或 `spectacle`（降级）；若本机 x11grab 挂起，设 `SCREENCTL_CAPTURE=spectacle`
- `tesseract` + 随包 `assets/tessdata/` 的 `chi_sim+eng` 语言包（自动设置 `TESSDATA_PREFIX`）
- `libX11` / `libXtst`、`Pillow`
- `sc` 极速客户端需要 `bash` + `curl` + `jq`（缺失自动回退 `python3 -m screenctl.cli`）

## 快速开始

```bash
cd scripts

# 启动常驻服务（一次即可，后台常驻）
python3 -m screenctl.cli serve

# 用极速客户端发指令（每条约 15~30ms）
./sc see                            # 截屏 + 2mm 切块 + OCR
./sc describe                       # 文字摘要 + 词框精确坐标
./sc click-text "确定"               # 按文字点 OCR 词框中心（最精准）
./sc click-cell c-045-112           # 按格子点中心（误差 ≤1mm）
./sc click 500 300                  # 绝对像素点击
./sc longpress 500 300 --seconds 1.2
./sc drag 300 300 800 700 --hold-before 0.3
./sc scroll -3
./sc hotkey ctrl+l
./sc paste "中文文本"                # 内置纯 X11 剪贴板，无需 xclip
./sc windows
```

无常驻服务时 `sc` 自动回退到 `python3 -m screenctl.cli`（支持全部命令），也可用 `SCREENCTL_AUTOSTART=1` 自动拉起服务。

动态 / 交互任务（游戏、动画）请使用实时监控模式：`live-daemon` 或 `./sc live-start`，配合 `./sc live-frame` / `./sc live-cells` / `./sc live-changed` / `./sc live-watch` 基于最新帧决策。

## 文档

- [SKILL.md](SKILL.md) — 技能说明、工作流、精度要点、实时监控与安全边界
- [references/commands.md](references/commands.md) — 完整指令集、坐标体系、参数与返回结构、HTTP API
- [scripts/screenctl/README.md](scripts/screenctl/README.md) — 工具包设计说明与架构细节

## 测试

```bash
cd scripts
python3 -m unittest discover -s screenctl/tests -v
```

## 安全边界

仅在本机、用户已授权的桌面环境使用；不用于提权、不绕过系统安全机制、不操作他人设备。API 只监听 `127.0.0.1`，令牌仅作本机进程隔离，请勿暴露到网络。涉及真实点击 / 输入时避免干扰用户正在操作的窗口。

## License

MIT — 见 [LICENSE](LICENSE)。
