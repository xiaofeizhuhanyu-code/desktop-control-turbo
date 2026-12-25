---
name: desktop-control
description: 让 WorkBuddy 感知并操作本机图形桌面（computer-use）。当任务需要“看屏幕/读屏幕上的文字/截图定位”“按屏幕上的文字或坐标点击”“模拟鼠标长按、拖拽、滑动、滚轮”“模拟键盘按键与快捷键”“枚举、激活或关闭窗口”“把屏幕切成 2mm 网格并精准定位点击”时应使用本 Skill。适用于 GUI 自动化、桌面操作代理、无障碍辅助、UI 测试等场景。仅在有 DISPLAY 的 Linux X11 环境可用；不用于提权、不用于绕过系统安全机制。
agent_created: true
---

# Desktop Control（桌面感知与自动化 · Turbo 版）

## Overview

提供一套自包含的本地工具 `screenctl` + 极速客户端 `sc`，让 WorkBuddy 能"看到"当前 X11 桌面并"动手"操作：
常驻高速截屏（~6ms/帧）→ 按 2mm 物理尺寸切成密集网格 → OCR 识别屏幕文字 → 按文字/格子/坐标精准点击，
以及**长按、拖拽（折线路径/长按后拖动/修饰键）、滑动、滚轮、键盘、快捷键、窗口管理**。所有动作写入本地 SQLite 审计日志。

**Turbo 架构**（实测对比，1920×1080，本环境）：

| 环节 | 原版 | Turbo 版 | 提升 |
|---|---|---|---|
| 截屏 | spectacle 550~820ms | 常驻 ffmpeg x11grab ~6ms | ~100× |
| 网格构建 | 42ms/帧 | 几何缓存，0ms/帧 | — |
| 实时指纹（36,322 格） | 419ms/帧 | 28ms/帧（整图降采样 4×4 量化） | ~15× |
| 实时监控帧率 | ~1Hz | ~5~6Hz | ~5× |
| SQLite 动作日志 | 16~35ms/次 | <1ms（WAL + NORMAL） | ~30× |
| **CLI 单条动作** | ~440~600ms | **`sc` 经预热服务 ~15~30ms** | **~20×** |
| **完整 `see`（截屏+OCR）** | ~1960ms | **~250~480ms** | **~5×** |

## 何时使用

- **动态/交互任务（游戏、动画、需要连续观察的界面）**：优先用"实时监控模式"（见下），
  不要反复调用静态 `see`——那样慢且会基于过期画面决策。
- 用户要求"帮我点击/长按/拖动屏幕上的某个按钮/文字/图标"。
- 需要读取屏幕上的文字（验证码除外、且仅限本机合法场景）或对截图做 OCR 定位。
- 需要模拟真实鼠标/键盘操作来完成 GUI 任务（填表、点按、滚动、拖拽、开关应用）。
- 需要枚举当前窗口、激活某窗口或关闭窗口。
- 需要"像安卓布局边界那样"把屏幕切成小格子并精确按格子点击。

不满足以下任一条件时不要用本 Skill：没有 X11 `DISPLAY`；任务目标是提权、绕过安全机制或操作他人设备。

## 环境与前置检查

工具用纯标准库 + 系统命令实现，运行时依赖：
- `DISPLAY` 已设置（本环境通常为 `:1`）；XTest 扩展可用。
- **截屏**：`ffmpeg`（x11grab，默认最快）、`spectacle`（降级备选）。
- **OCR**：`tesseract` + 随包 `assets/tessdata/` 的 `chi_sim+eng` 语言包，自动设置 `TESSDATA_PREFIX`。
- **输入注入**：`libX11`/`libXtst`（ctypes 调用，已 `XInitThreads` 保证多线程安全）。
- **极速客户端 `sc`**：`bash` + `curl` + `jq`（缺失则自动回退 `python3 -m screenctl.cli`）。
- `Pillow`（图像处理）。剪贴板粘贴**无需 xclip**：内置纯 X11 剪贴板所有者。

先做一次快速自检：

```bash
cd <SKILL_DIR>/scripts
python3 -m screenctl.cli see      # 应输出 143x254 格、单格约 2mm
python3 -m screenctl.cli grid-info # O(1)，不截屏
```

其中 `<SKILL_DIR>` 是本 Skill 的根目录（含 SKILL.md 的目录）。

## 极速开始（推荐：常驻服务 + `sc`）

**第一步：启动常驻服务**（一次即可，后台常驻，CLI 与 `sc` 自动连接）：

```bash
cd <SKILL_DIR>/scripts
python3 -m screenctl.cli serve          # 用工具的后台任务方式运行
```

**第二步：用 `sc` 发指令**，每条约 15~30ms（无 Python 启动开销）：

```bash
./sc see                                          # 截屏+2mm切块+OCR
./sc describe                                     # 文字摘要 + 词框精确坐标（复用新鲜帧，~12ms）
./sc click-text "确定"                             # 按文字点词框中心（最精准）
./sc click-cell c-045-112                         # 按格子点中心（误差 ≤1mm）
./sc click 500 300                                # 绝对像素点击
./sc longpress 500 300 --seconds 1.2               # 长按
./sc longpress --text "图标" --seconds 1.0          # 按文字长按
./sc drag 300 300 800 700                         # 拖拽（默认 0.20s）
./sc drag 300 300 800 700 --duration 0             # 极速拖拽
./sc drag 300 300 800 700 --hold-before 0.3        # 长按 0.3s 后拖动
./sc drag 300 300 800 700 --path '[[500,250],[650,650]]'  # 折线拖拽
./sc drag 300 300 800 700 --hold-keys ctrl         # 按住 Ctrl 拖拽（复制）
./sc drag --text1 "文件A" --text2 "文件夹B"         # 按文字起终点拖拽
./sc scroll -3                                    # 滚轮向下 3 格
./sc scroll 2 --horizontal                        # 横向滚轮
./sc hotkey ctrl+l                                # 快捷键
./sc paste "中文文本"                              # 粘贴（无需 xclip）
./sc windows                                      # 列出窗口
```

`sc` 输出 JSON（`{"ok":..., "action":..., "detail":..., "data":...}`），无常驻服务时自动回退到 `python3 -m screenctl.cli`（同样支持上述全部命令）。
也可设置 `SCREENCTL_AUTOSTART=1` 让 CLI 在无常驻服务时自动拉起（默认关闭，避免隐藏常驻）。

要"看清"密集网格，用局部放大视图（全屏画 3.6 万个标签会糊）：

```bash
./sc grid-region 400 60 560 180 --zoom 6
# 返回放大图路径，每个格子标注其中心像素坐标，可直接拿去精准点击
```

## 精度要点（关键）

- **按文字点击优先**：`click_text` 落在 OCR **词框的精确中心**（像素级），与网格粒度无关。
  这是最准的路径，日志会记录落点是"词框中心"还是"格子中心"。
- **按格子点击**：`click_cell c-045-112` 落在格中心。网格按物理尺寸 2mm 切分
  （DPI 96 → 3.78px/mm，1920×1080 得 143×254=36,322 格，单格约 7.56px）。
- 网格定位全部 O(1)：`行=⌊y/格高⌋、列=⌊x/格宽⌋`，id `c-行-列` 直接解析，几何对象按参数缓存，不遍历 3.6 万对象。
- 数据库只存"有文字的格子"，避免每帧写 3.6 万行；OCR 文字由 Frame 独立持有，不污染缓存网格。

## 帧缓存（Turbo 关键）

`click_text` / `describe` / `grid_region` 在 `settings.frame_max_age`（默认 1.0s）内的帧**直接复用**，
避免每次动作都重新截屏 + OCR。需要强制刷新时用 `click-text "确定" --refresh` 或 `see`。

## 实时监控模式（动态任务首选）

静态 `see` 含 OCR 约 250~480ms，且基于"某一瞬间"的画面；对游戏、动画、
需要连续跟踪的界面太慢、易基于过期画面判断。实时监控解决这个：后台每 0.2s
高速截屏 + 算每格 4×4 量化签名（~28ms），检测变化，OCR 低频缓存（2s），随时查询最新状态。

**启动守护进程**（常驻后台，~5~6Hz）：
```bash
python3 -m screenctl.cli live-daemon        # 前台常驻；用工具的后台任务方式运行
# 或在已运行的 serve 服务内：./sc live-start
```

**随时查询**（独立进程，毫秒级读状态文件）：
```bash
./sc live-status              # 帧率/帧数/年龄/错误
./sc live-frame               # 最新帧：路径+网格+变化格+OCR文字
./sc live-changed             # 最近变化的格子列表
./sc live-cell R C            # 某格：签名hash+是否变化+文字
./sc live-cells --r1 0 --c1 0 --r2 9 --c2 12   # 区域签名矩阵
./sc live-ocr                 # 最新OCR文字与词框（缓存）
./sc live-watch R C --timeout 5   # 等待某格变化（点击后等响应）
```

**用签名识别图标（关键）**：
- 每个格子有一个内容签名（32 位 hex），相同图案/相同画面 -> 相同签名。
- `live-cells` 返回区域的签名矩阵，可直接把图标聚类（统计相同 hash 的格子），
  无需视觉模型逐格读图、也无需 OCR。适合棋盘类、图标类游戏。
- `changed` 字段标出相对上一帧变化的格子，用于判断"我的点击是否生效"。

**决策循环**（动态任务）：`live-frame` 读最新帧 → `live-cells` 拿签名矩阵 → 执行点击/长按/拖拽 → `live-changed` 或 `live-watch` 等界面响应 → 重复，永远基于最新帧。

## 推荐工作流

1. **先感知**：`see` 或 `describe` 一次，拿到当前屏幕文字与网格参数。
2. **定位目标**：
   - 目标文字清晰可见 → 用 `describe` 找到该词，记下其 `center`，或直接 `click-text`。
   - 目标在某个图标/无文字区域 → 用 `grid-region` 放大看坐标，或读 `describe` 的 words。
3. **执行动作**：优先 `click-text`；无文字则用 `click-cell` 或 `click x y`；需要长按/拖动用对应命令。
4. **验证结果**：动作后再 `see`（或动态任务用 `live-changed`），确认界面变化；必要时重试或调整坐标。
5. **复杂语义目标**（如"关闭右上角那个弹窗"）：可接视觉模型，
   配置 `settings.vision_enabled=True` 与 endpoint 后用 `achieve`，默认关闭。

连续多步操作可用 `batch` / `POST /batch` 一次下发，减少往返：

```bash
curl -s -H 'X-ScreenCtl-Token: local-dev-token' -H 'Content-Type: application/json' \
  -d '{"steps":[{"op":"see"},{"op":"click_text","text":"确定"}]}' \
  http://127.0.0.1:8765/batch
```

## 本机 HTTP API（可选）

适合需要程序化调用的场景：仅绑定 127.0.0.1，带令牌与 Host 校验。

```bash
python3 -m screenctl.cli serve --port 8765
# 请求头：X-ScreenCtl-Token: local-dev-token
# POST /command  {"op":"long_press","x":500,"y":300,"seconds":1.2}
# POST /command  {"op":"drag","x1":300,"y1":300,"x2":800,"y2":700,"path":[[500,250]],"hold_before":0.2}
# POST /batch    {"steps":[...]}
# GET  /frame    当前帧摘要；GET /frame/image 当前帧图；GET /history 操作日志
```

令牌可用环境变量 `SCREENCTL_TOKEN` 修改。不要把服务暴露到网络。

## 安全边界（必须遵守）

- 只在本机、用户已授权的桌面环境使用；不用于提权，不用于绕过系统安全机制。
- **不禁用用户物理输入**：快捷键是"模拟按下"，不是屏蔽按键。
- **fail-safe**：鼠标移到屏幕左上角会中止正在进行的自动化动作。
- 常驻服务需用户/编排层显式启动（`serve`），默认不自启动、不隐藏；关闭窗口走 WM 优雅协议。
- 涉及真实点击/输入时，避免干扰用户正在操作的窗口；必要时先确认。
- 所有动作记录在 `scripts/screenctl/store/screenctl.db`（SQLite），可审计。

## 资源

- `scripts/sc` — 极速 shell 客户端（~10~30ms/命令）
- `scripts/screenctl/` — 完整工具包（core/fastcap、core/clipboard、core/api/store/cli/tests）
- `references/commands.md` — 指令集、坐标体系、参数与返回结构参考
- `scripts/screenctl/README.md` — 工具包设计说明与架构细节
