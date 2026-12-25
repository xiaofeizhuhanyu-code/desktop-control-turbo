# screenctl — 本地桌面感知与自动化工具包

一个无需第三方 pip 包即可运行的“计算机使用（computer-use）”工具：能看到屏幕、把画面切成**物理尺寸约 2mm 见方**的小区块并识别文字、用坐标模拟点击/长按/拖拽/滚轮/键盘/快捷键，并通过本机 API 或命令行被调用。

## 精度设计（本次重点）

屏幕按物理毫米切格：DPI 96 → 3.78 px/mm，`cell_mm=2.0` → 每格约 7.56px。
1920×1080 被切成 **143 行 × 254 列 = 36,322 格**，单格实测 **2.000 × 1.998 mm**。

两条点击路径的精度：
- **按文字点击（推荐，最精准）**：`click_text` 落在 OCR **词框的精确中心**（像素级），
  与网格粒度无关。日志会记录落点是"词框中心"还是"格子中心"。
- **按格子点击**：`click_cell c-045-112` 落在格子中心，误差 ≤ 半格（约 1mm）。
- 网格定位全部 O(1)：按 `行=⌊y/格高⌋、列=⌊x/格宽⌋` 直接换算，id `c-045-112` 直接解析行列，
  不遍历 3.6 万个对象；数据库只落"有文字的格子"，避免写 3.6 万行。

设计目标与边界：
- **纯本地**：API 只监听 `127.0.0.1`，带令牌认证与 Host 校验。
- **可见可控**：每次截屏落盘、每个动作写入 SQLite 审计日志；不提权、不常驻隐藏、不屏蔽用户物理输入。
- **快捷键 = 模拟按下**（如 `ctrl+l`），不是禁用用户按键。
- **fail-safe**：鼠标移到屏幕左上角会让自动化动作立即中止。
- 复杂场景可接入视觉模型；默认关闭、可插拔。

---

## Turbo 加速（v0.2）

- `core/fastcap.py`：常驻 `ffmpeg x11grab` MJPEG 管道，抓帧 ~6ms（原 spectacle 550~820ms），
  自动降级到单次 ffmpeg / spectacle。
- `core/clipboard.py`：纯 Xlib 剪贴板所有者，中文粘贴无需 xclip。
- `Grid.from_screen` 按参数缓存几何；`Frame` 独立持有 OCR 文字，避免每帧重建 3.6 万对象。
- `core/live.py` 用整图降采样 4×4 量化签名替代逐格 dhash（28ms vs 419ms），实时监控 ~5~6Hz。
- `store/db.py` 开启 WAL + synchronous=NORMAL；OCR 经 tesseract stdin 管道；帧按 1s 复用。
- `api/server.py` + `scripts/sc`：常驻预热服务 + curl 极速客户端，单条动作 ~15~30ms。
- `core/xlib.py` 启用 `XInitThreads` 并对所有 Xlib 调用加锁，保证多线程服务稳定。
- 手势增强：`long_press` / `drag` 支持 text/cell 定位、折线路径、长按后拖动、修饰键、鼠标键、横向滚轮。

## 1. 环境依赖

| 能力 | 依赖 | 本环境状态 |
|---|---|---|
| 截屏 | `ffmpeg`（x11grab，默认）/ `spectacle`（降级） | 已安装 ✓ |
| 输入注入 | `libX11` / `libXtst`（XTest 扩展） | 已安装 ✓ |
| OCR | `tesseract` + `eng`/`chi_sim` 语言包 | 已安装 ✓，语言包随包附带 |
| 图像处理 | `Pillow` | 已安装 ✓ |
| 其他 | Python 3.10+ 标准库 | ✓ |

语言包放在 `assets/tessdata/`（含 `configs/`、`tessconfigs/`），导入时自动设置 `TESSDATA_PREFIX`，无需系统级安装。

## 2. 快速开始

```bash
# 方式 A：从工作区根目录（screenctl 的上一级）
cd <workspace>
python3 -m screenctl.cli see

# 方式 B：从任意位置用直接入口
python3 <workspace>/screenctl/main.py see

# 下面示例统一用 python3 -m screenctl.cli（方式 A）
# 截屏 + 2mm 切块 + OCR（刷新当前帧）
python3 -m screenctl.cli see

# 当前屏幕的文字摘要（含网格参数与每个词的精确框）
python3 -m screenctl.cli describe

# 网格几何参数（行列数、单格 mm/px、DPI）
python3 -m screenctl.cli grid-info

# 全屏网格线（太密不画标签）；看清局部用放大视图
python3 -m screenctl.cli grid
python3 -m screenctl.cli grid-region 400 60 560 180 --zoom 6   # 局部放大，标注每格中心坐标

# 按屏幕文字点击（最精准：点词框中心，像素级）
python3 -m screenctl.cli click-text "确定"

# 按格子点击（误差 ≤ 1mm；id 为 3 位行-列，如 c-045-112）
python3 -m screenctl.cli click-cell c-045-112

# 坐标操作
python3 -m screenctl.cli click 500 300
python3 -m screenctl.cli longpress 500 300 --seconds 1.0
python3 -m screenctl.cli drag 300 300 800 700
python3 -m screenctl.cli scroll -3

# 键盘 / 快捷键
python3 -m screenctl.cli hotkey ctrl+l
python3 -m screenctl.cli key Escape
python3 -m screenctl.cli type "hello"

# 窗口
python3 -m screenctl.cli windows
python3 -m screenctl.cli close-all

# 原始指令（JSON）
python3 -m screenctl.cli command '{"op":"click_text","text":"确定"}'

# 操作日志
python3 -m screenctl.cli history
```

## 3. 本机 HTTP API

启动：

```bash
python3 -m screenctl.cli serve --port 8765
```

所有请求需带令牌头：`X-ScreenCtl-Token: local-dev-token`（可用环境变量 `SCREENCTL_TOKEN` 修改）。
服务只绑定 `127.0.0.1`，并拒绝非本机 Host 头。

```bash
T='X-ScreenCtl-Token: local-dev-token'

# 健康
curl -s http://127.0.0.1:8765/health

# 执行单条指令
curl -s -H "$T" -H 'Content-Type: application/json' \
  -d '{"op":"click_text","text":"确定"}' \
  http://127.0.0.1:8765/command

# 批量指令
curl -s -H "$T" -H 'Content-Type: application/json' \
  -d '{"steps":[{"op":"see"},{"op":"hotkey","keys":["ctrl","l"]}]}' \
  http://127.0.0.1:8765/batch

# 取当前帧 / 网格图（PNG）
curl -s -H "$T" http://127.0.0.1:8765/frame
curl -s -H "$T" http://127.0.0.1:8765/frame/grid -o grid.png

# 历史 / 检索
curl -s -H "$T" 'http://127.0.0.1:8765/history?limit=20'
curl -s -H "$T" 'http://127.0.0.1:8765/search?q=确定'
```

## 4. 指令集（JSON DSL）

一条指令是 `{"op": "...", 参数...}`，由 `CommandDispatcher.execute()` 分发。CLI 与 API 共用同一套。

| op | 关键参数 | 说明 |
|---|---|---|
| `see` | `ocr?` | 截屏、2mm 切块、OCR，刷新当前帧 |
| `describe` | — | 返回文字摘要、网格参数、每个词的精确框 |
| `grid_info` | — | 网格几何：行列数、单格 mm/px、DPI |
| `grid_region` | `x1,y1,x2,y2,zoom?` | 局部放大网格视图（标注每格中心坐标） |
| `click` | `x,y,button?` | 绝对像素点击 |
| `click_norm` | `nx,ny` | 归一化(0~1)点击 |
| `click_cell` | `cell` | 按区块 id 点击其中心 |
| `click_text` | `text,refresh?` | 按文字点击 OCR 词框精确中心（最精准，像素级） |
| `double_click` / `right_click` | `x,y` | 双击 / 右键 |
| `long_press` | `x,y,seconds?` | 长按 |
| `drag` / `swipe` | `x1,y1,x2,y2,duration?` | 拖拽 / 滑动 |
| `scroll` | `amount,x?,y?` | 滚轮，正数向上 |
| `key` | `key` | 单键，如 `Escape`、`Return` |
| `hotkey` | `keys:[...]` | 快捷键，如 `["ctrl","l"]` |
| `type` | `text` | ASCII 逐字输入 |
| `paste` | `text` | 剪贴板粘贴，支持中文 |
| `windows` | — | 列出窗口 |
| `close_windows` | `skip?` | 优雅关闭普通应用窗口 |
| `search` | `text,limit?` | 在历史 OCR 中检索 |
| `history` | `limit?,action?` | 操作审计日志 |
| `achieve` | `goal,max_steps?` | 复杂目标 → 视觉模型 |
| `batch` | `steps:[...],stop_on_error?` | 顺序执行多条 |

## 5. 简单场景 vs 复杂场景

- **简单（默认路径，零模型调用）**：`click_text` / `click_cell` / 坐标点击。
  OCR 把屏幕文字定位到区块，`click_text("确定")` 会找到写着“确定”的区块并点其中心。
- **复杂（可选）**：`achieve("点击右上角的关闭按钮")`。
  需要先把 `settings.vision_enabled=True` 并配置 `vision_endpoint` / `vision_api_key` / `vision_model`；
  视觉模型按 OpenAI Chat Completions 协议返回结构化动作，agent 循环执行直到完成。

## 6. 目录结构

```
screenctl/
├── __init__.py
├── config.py              配置（显示、网格、OCR、API、视觉）
├── cli.py                 命令行入口
├── core/
│   ├── xlib.py            ctypes 封装：X11 属性、XTest 输入
│   ├── screen.py          截屏、2mm 网格(Grid O(1)定位)、OCR 词框、网格可视化
│   ├── models.py          Coordinate / ActionResult
│   ├── input.py           鼠标/键盘动作 + fail-safe
│   ├── windows.py         窗口枚举/激活/关闭（EWMH）
│   ├── vision.py          视觉模型可插拔接口
│   └── agent.py           决策层：简单直点 / 复杂走模型 + 审计
├── api/
│   ├── commands.py        指令集分发（JSON DSL）
│   └── server.py          本机 HTTP API
├── store/
│   └── db.py              SQLite：动作日志、快照、区块文字
├── assets/tessdata/       OCR 语言包与配置（中/英）
├── snapshots/             截屏与网格图
├── logs/
└── tests/                 18 项自动化测试
```

## 7. 测试

```bash
python3 -m unittest discover -s screenctl/tests -v
# Ran 18 tests ... OK
```

## 8. 安全说明

- 仅用于本机、你有权限操作的桌面环境；不要用于他人设备或绕过系统安全机制。
- API 令牌只是本机进程的简单隔离手段，不是强认证；不要把它暴露到网络。
- fail-safe：把鼠标移到屏幕左上角可中止正在进行的自动化动作。
- 关闭窗口走 WM 的优雅关闭协议；不会强杀进程、不会提权。
