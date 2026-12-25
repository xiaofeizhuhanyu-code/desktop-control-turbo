# screenctl 指令参考

所有入口（CLI、本机 HTTP API、Python API）共用同一套 JSON 指令 DSL：
`{"op": "...", 参数...}`，由 `api/commands.py` 的 `CommandDispatcher.execute()` 分发。

## 坐标体系

`core/models.py` 的 `Coordinate` 支持四种定位，解析后得到绝对像素 `(x, y)`：

| kind | CLI 命令 | 参数 | 落点 |
|---|---|---|---|
| absolute | `click X Y` | `x,y` 像素 | 精确像素 |
| norm | （API/DSL） | `nx,ny` 0~1 | 归一化换算 |
| cell | `click-cell ID` | `cell`，如 `c-045-112` | 格子中心，误差 ≤ 半格约 1mm |
| text | `click-text 文本` | `text` | **OCR 词框中心（像素级，最精准）** |

`cell` id 格式 `c-行-列`（3 位），旧格式 `c-3-4`（位数不定）也兼容。
`click_text` 匹配规则：先完全相等（忽略大小写），再子串包含；返回置信度最高的匹配词。

## 指令表

| op | 关键参数 | 说明 |
|---|---|---|
| `see` | `ocr?` | 截屏、2mm 切块、OCR，刷新当前帧；返回网格参数 |
| `describe` | — | 返回文字摘要、网格参数、每个词的精确框、有文字的格子 |
| `grid_info` | — | 行列数、单格 mm/px、DPI |
| `grid_region` | `x1,y1,x2,y2,zoom?` | 局部放大网格视图，标注每格中心坐标，返回图片路径 |
| `click` | `x,y` 或 `text` / `cell` / `nx,ny`；`button?` | 统一坐标点击；button ∈ left/middle/right |
| `click_norm` | `nx,ny` | 归一化点击 |
| `click_cell` | `cell` | 按格子 id 点中心 |
| `click_text` | `text,refresh?` | 按文字点 OCR 词框中心（最精准）；`refresh` 默认自动复用 1s 内帧 |
| `double_click` | `x,y` 或 `text` / `cell`；`interval?` | 双击 |
| `right_click` / `middle_click` | `x,y` 或 `text` / `cell` | 右键 / 中键 |
| `long_press` | `x,y` 或 `text` / `cell`；`seconds?`,`duration?`,`button?`,`hold_keys?` | 长按（默认 1.0s），可指定鼠标键与按住的修饰键 |
| `drag` | `x1,y1,x2,y2` 或 `text1,text2` / `cell1,cell2`；`duration?`,`button?`,`hold_before?`,`hold_after?`,`path?`,`steps?`,`hold_keys?` | 拖拽（按下→移动→抬起），支持折线路径、长按后拖动、修饰键 |
| `swipe` | `x1,y1,x2,y2,duration?` | 滑动（语义同拖拽） |
| `scroll` | `amount,x?,y?`,`horizontal?`,`text?`,`cell?` | 滚轮，正数向上/向右、负数向下/向左 |
| `key` | `key` | 单键，如 `Escape`、`Return`、`Tab`、`a` |
| `hotkey` | `keys:[...]` | 快捷键，如 `["ctrl","l"]` 或 `["ctrl","shift","t"]` |
| `type` | `text` | ASCII 零间隔批量输入 |
| `paste` | `text` | 经剪贴板粘贴，支持中文（内置纯 X11 剪贴板所有者，无需 xclip） |
| `windows` | — | 列出窗口（id/标题/位置/尺寸） |
| `close_windows` | `skip?:[wid]` | 优雅关闭普通窗口（走 WM 协议） |
| `search` | `text,limit?` | 在历史 OCR 区块文字中检索 |
| `history` | `limit?,action?` | 查询操作审计日志 |
| `achieve` | `goal,max_steps?` | 复杂目标 → 视觉模型（默认关闭，需配置） |
| `batch` | `steps:[...],stop_on_error?` | 顺序执行多条指令 |
| `live_start` / `live_stop` | `interval?`,`ocr_interval?` | 在常驻服务内启停实时监控 |
| `live_status` | — | 监控状态：帧率/帧数/数据年龄/错误 |
| `live_frame` | `hashes?` | 最新帧：截图路径+网格+变化格+OCR文字（+可选全量指纹） |
| `live_cell` | `r,c` | 某格：签名hash+是否变化+该格文字 |
| `live_cells` | `r1?,c1?,r2?,c2?` | 区域签名矩阵（图标聚类/棋盘识别用） |
| `live_changed` | — | 最近变化的格子列表 |
| `live_ocr` | — | 最新 OCR 文字与词框（缓存，低频更新） |
| `live_wait` | `r,c,timeout?` | 等待某格变化（点击后等界面响应） |

### 手势参数示例

```json
{"op": "long_press", "text": "图标", "seconds": 1.5, "button": "right", "hold_keys": ["shift"]}
{"op": "drag", "x1": 300, "y1": 300, "x2": 800, "y2": 700,
 "duration": 0.25, "hold_before": 0.2, "path": [[500, 250], [650, 650]], "hold_keys": ["ctrl"]}
{"op": "drag", "text1": "文件A", "text2": "文件夹B", "duration": 0}
{"op": "scroll", "amount": 2, "horizontal": true}
```

## 实时监控（动态任务）

启动 `live-daemon` 或 `live_start` 后，其他 CLI / `sc` 命令通过状态文件 `logs/live_state.json`
跨进程读取最新状态（毫秒级）。`live_cells` 的签名矩阵把相同图标聚成相同 hash，
可直接用于棋盘配对——不需要视觉模型逐格读图。实时截图以 JPEG 存在
`snapshots/live_*.jpg`，滚动保留 60 张。稳态约 5~6Hz（常驻 ffmpeg 截屏 ~6ms + 4×4 量化签名 ~28ms）。

## 返回结构

`ActionResult`：`{ok: bool, action: str, detail: str, data: any, ts: float}`。
CLI 默认打印人类可读格式；加全局 `--json`（放在子命令前）输出 JSON。

`click_text` 的 `data` 示例：

```json
{
  "x": 429, "y": 12,
  "source": "词框中心(424,10)-(435,15)",
  "word": {"text": "2", "conf": 95.62,
           "x1": 424, "y1": 10, "x2": 435, "y2": 15, "center": [429, 12]}
}
```

`grid_info` 的 `data` 示例（1920×1080 @96dpi，cell_mm=2.0）：

```json
{"rows":143, "cols":254, "total":36322,
 "cell_px":[7.559,7.552], "cell_mm":[2.0,1.998], "dpi":96}
```

## 网格几何（core/screen.py 的 Grid）

- `rc(x, y)` → `(row, col)`：`col=⌊x/cell_w⌋, row=⌊y/cell_h⌋`，边界钳制，O(1)。
- `cell_at(x, y)` → Cell：`cells[row*cols + col]`，O(1)。
- `find_cell("c-045-112")` → Cell：直接解析 id 中的行列，O(1)。
- `Grid.from_screen(w, h, rows?, cols?, cell_mm?)`：默认用 `settings.cell_mm=2.0`；
  若显式给 `rows` 与 `cols` 则用固定网格（兼容旧调用/测试）。

可视化：
- `overlay_grid(img, grid, labels?, max_labels?)`：全屏网格线；格子太密默认不画标签。
- `grid_region(img, grid, x1,y1,x2,y2, zoom)`：裁剪指定区域并按 zoom 放大，
  画网格线并在每个格子标注其中心像素坐标（标签宽度按格子自适应，避免重叠）。

## 本机 HTTP API

启动：`python3 -m screenctl.cli serve --port 8765`

认证：`X-ScreenCtl-Token: local-dev-token`（或环境变量 `SCREENCTL_TOKEN`）。
仅绑定 127.0.0.1，并拒绝非本机 Host 头（伪造返回 403）。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 健康检查，无需令牌 |
| POST | `/command` | 执行单条指令 |
| POST | `/batch` | 执行多条（`{"steps":[...]}`） |
| GET | `/frame` | 当前帧摘要（文字/网格/词框） |
| GET | `/frame/image` | 当前帧原始图（JPEG/PNG） |
| GET | `/frame/grid` | 当前帧网格线 PNG |
| GET | `/history?limit=&action=` | 操作日志 |
| GET | `/search?q=` | 历史 OCR 检索 |

curl 示例：

```bash
T='X-ScreenCtl-Token: local-dev-token'
curl -s -H "$T" -H 'Content-Type: application/json' \
  -d '{"op":"click_text","text":"确定"}' http://127.0.0.1:8765/command
```

## 极速客户端 `sc`

`scripts/sc` 在常驻服务（`serve`）在线时直接 `curl` 调用本机 HTTP API（~10~30ms/条），
无常驻服务时自动回退 `python3 -m screenctl.cli`。用法与 CLI 一致：

```bash
./sc see
./sc longpress 500 300 --seconds 1.2
./sc drag 300 300 800 700 --duration 0.2 --hold-before 0.2 --path '[[500,250]]'
./sc click-text "确定"
```

## 配置（config.py，可用环境变量）

- `DISPLAY`：X11 display，默认 `:1`。
- `SCREENCTL_CAPTURE`：截屏后端 `auto`（默认，常驻 ffmpeg）/ `ffmpeg-live` / `ffmpeg-once` / `spectacle`。
- `SCREENCTL_TOKEN`：API 令牌，默认 `local-dev-token`。
- `SCREENCTL_AUTOSTART=1`：允许 CLI 无常驻服务时自动拉起服务（默认关闭）。
- `OPENAI_API_KEY`：仅视觉模型用（默认关闭）。
- `Settings`：display / capture_backend / capture_fps=30 / cell_mm=2.0 / dpi=96 /
  grid_rows/cols=0（自动）/ default_move_duration=0.0 / default_click_delay=0.012 /
  default_drag_duration=0.20 / key_delay=0.004 / frame_max_age=1.0 /
  ocr_lang=`chi_sim+eng` / ocr_psm=11 / live_interval=0.2 / live_ocr_interval=2.0 /
  live_signature_size=4 / db_fast=True / fail_safe_enabled=True / api_host/port / vision_*。
  直接改 `config.py` 里的 `Settings` 默认值即可调整。

## 排错

- 截屏失败 → 确认 `DISPLAY` 正确、`ffmpeg` 可用；必要时设 `SCREENCTL_CAPTURE=spectacle` 降级。
- OCR 无文字 → 确认 `assets/tessdata` 下有 `eng.traineddata`、`chi_sim.traineddata` 和 `configs/tsv`；
  tesseract 经 stdin 管道输入，TSV 参数顺序必须是 `stdin stdout -l LANG --psm N tsv`（tsv 最后）。
- 点击没落点 → 检查鼠标是否在左上角 fail-safe 区；`input.move` 会做 ≤3 次轻量落点校验。
- 中文粘贴失败 → 本版内置纯 X11 剪贴板所有者，无需 xclip；若目标应用不支持 UTF8_STRING 可安装 xclip。
- 窗口列表为空 → 环境可能无窗口管理器；属环境限制，API 会如实返回空列表。
