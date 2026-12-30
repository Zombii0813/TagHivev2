# TagHive

基于标签的桌面文件管理工具：给文件加标签，再按标签、名称、类型和目录组合检索。标签存在应用自己的数据里，不改动文件本身。采用 Tauri + Vue 3 + Python Sidecar 架构。

## 功能

- **标签**：一个文件可以加多个标签，标签支持父子层级，按工作区隔离，另有全局标签
- **搜索与筛选**：文件名搜索，可与类型、标签、目录范围组合
- **浏览方式**：全部文件、蜂巢导航、文件夹树窗、资源管理器四种模式；浏览器式多标签页，各自记住浏览位置，可以排序、重命名和固定
- **媒体库**：把视频（也可收录图片、音频）按导演、演员、类型等「浏览维度」摆成海报墙，支持多维度交叉筛选、片名年份、自定义封面与照片墙；它只是标签的一种浏览方式，不移动也不复制文件
- **预览与缩略图**：图片、视频等文件预览，缩略图自动生成并缓存
- **实时监控**：工作区里的外部新增、修改、删除自动更新索引
- **文件操作**：移动、复制、重命名、删除；支持从系统文件管理器拖入，或复制、剪切后 Ctrl+V 粘贴
- **标签数据随工作区走**：标签、媒体库信息、封面与照片保存在工作区根目录的隐藏文件 `.taghive.thepack` 里（专有格式），换机器添加工作区时自动读回
- **大库**：虚拟滚动，10 万级文件也能流畅浏览

### 使用须知

- 删除一律移入系统回收站；网络盘、映射盘、U 盘等没有回收站的位置会拒绝删除
- 在应用内移动文件，同一工作区内保留标签；在应用外改名（同一目录内）或移到同一工作区的其他目录也保留标签，同时改名又换目录的认不出来
- 工作区所在的盘不可达时（移动硬盘拔出、网络盘断开）不清理索引与标签
- 复制或搬动工作区时连同隐藏文件 `.taghive.thepack` 一起带走，标签才会跟过去（复制整个文件夹会自动带上，进去全选时先显示隐藏文件）；它能挡住其他软件打开，但不是加密保管
- 升级后数据库自动迁移，旧版本打不开迁移后的数据库；需要保留回退余地时，升级前先备份数据目录里的 `taghive.db`

各功能的详细行为见 [详细说明](docs/reference.md)。

## 技术架构


| 层   | 技术                                                                   | 职责                                       |
| ------ | ------------------------------------------------------------------------ | -------------------------------------------- |
| 前端 | Vue 3 + TypeScript、Element Plus、Pinia                                | 界面，通过 `/api` 与 `/socket.io` 调用后端 |
| 外壳 | Tauri 2（Rust）                                                        | 窗口、系统对话框、Python Sidecar 进程管理  |
| 后端 | Python FastAPI、Socket.IO、SQLAlchemy + SQLite、Watchdog、Pillow、PyAV | 数据库、文件扫描与监控、缩略图             |

## 快速开始

### 环境要求

- Node.js 20+
- Python 3.12+ 与 [uv](https://docs.astral.sh/uv/)
- Rust 与 Tauri CLI 2.x

视频缩略图由 PyAV（内置 FFmpeg）生成，不需要另装 ffmpeg。

### 安装依赖

```bash
# 前端
cd src-ui
npm ci

# Python（uv 自动创建 src-python/.venv）
cd ../src-python
uv sync --python 3.12

# Tauri CLI
cd ..
cargo install tauri-cli --version "^2.0.0" --locked
```

### 运行

在项目根目录执行，Tauri 会自动启动 Python Sidecar 和前端开发服务器：

```bash
cargo tauri dev
```

## 开发

### 单独启动各层

调试单层时分别启动：

```bash
# 终端 1：Python Sidecar，默认 http://127.0.0.1:8721
cd src-python
uv run python -m app.main

# 终端 2：前端开发服务器，端口 5173，/api 与 /socket.io 代理到 Sidecar
cd src-ui
npm run dev
```

### Python 解释器与数据目录

Tauri 启动 Sidecar 时按以下顺序选择 Python 解释器：

1. 环境变量 `TAGHIVE_PYTHON_PATH`（临时覆盖）
2. 配置文件 `src-tauri/config.json`（未纳入版本控制）
3. 自动检测：`src-python/.venv`，其次系统的 `python` / `python3`

```powershell
$env:TAGHIVE_PYTHON_PATH = "D:\path\to\python.exe"
cargo tauri dev
```

`src-tauri/config.json` 示例：

```json
{
  "python": {
    "type": "uv",
    "path": "src-python/.venv/Scripts/python.exe"
  },
  "data_dir": ".taghive"
}
```

- `python.path`：Python 可执行文件路径，支持 `~`；`python.type` 只用于日志
- `data_dir`：数据目录（数据库、缩略图、上传的封面与照片），默认是运行目录下的 `.taghive`；可以写相对路径、绝对路径或 `~` 开头的路径

### 测试

```bash
cd src-python
uv run pytest

cd ../src-ui
npm run test:review    # 审查回归测试
npm run test:library   # 媒体库测试
npm run build          # 类型检查 + 生产构建
```

### 约定

- 新增接口：在 `src-python/app/api/routes.py` 加路由，成组的接口可以另建路由文件并在 `src-python/app/api/__init__.py` 注册，路径前缀保持 `/api`；再到 `src-ui/src/api/` 加客户端方法，到 `src-ui/src/types/index.ts` 加类型
- 新增组件：放在 `src-ui/src/components/`，使用 Composition API 与 Element Plus
- 修改界面前先看 [界面布局说明](docs/ui-layout.html)，按模块编号定位；它是生成文档，命名源在 `scripts/ui_module_registry.py`

### 多机环境比对

多台机器上 `cargo tauri dev` 表现不一致时，用 `scripts/env-report.py` 采集环境配置（只读，仅依赖标准库）再对比：

```bash
python scripts/env-report.py                              # 报告写入 .taghive/env-report-<主机名>.json
python scripts/env-report.py --quiet                      # 只看指纹与排查提示
python scripts/env-report.py --compare pc-a.json pc-b.json
```

差异常见于 `src-tauri/config.json`、WebView2 Runtime 版本、`Cargo.lock` 的本地改动、系统代码页与显示缩放。

## 构建

### 一键构建

在项目根目录执行，依次完成环境检查、Sidecar 打包、前端依赖安装和 `cargo tauri build`：

```bash
uv run --project src-python python scripts/build.py
```

- `--skip-sidecar`：复用已有的 `src-tauri/resources/taghive-sidecar`
- `--npm-install`：强制执行 `npm install`（默认只在缺 `node_modules` 时执行）
- `--skip-tauri`：只打包 Sidecar

### 分步构建

```bash
# 1. 打包 Python Sidecar
uv run --project src-python python scripts/build-sidecar.py

# 2. 构建 Tauri 应用
cargo tauri build
```

### 产物

安装包在 `src-tauri/target/release/bundle/`：

- **Windows**：`TagHive_<version>_x64-setup.exe`（NSIS）。需要 MSI 时在 `src-tauri/tauri.conf.json` 的 `bundle.targets` 里加上 `"msi"`
- **macOS**：`dmg`
- **Linux**：`AppImage` 或 `deb`

生产构建默认不输出 sourcemap，需要调试时设环境变量 `TAGHIVE_SOURCEMAP=1` 再构建。只想本地试跑打包后的应用时用 `cargo tauri build --debug`。

打包后的应用自带 Python Sidecar，不需要 Python 环境。Sidecar 日志在应用内的 **设置 → 查看日志** 里查看。

### 版本号

在项目根目录运行以下命令，同步更新 Tauri、Cargo 和 Python 的发布版本号及锁文件。

```bash
python scripts/bump_version.py                  # 查看当前版本
python scripts/bump_version.py patch --dry-run  # 预览变更
python scripts/bump_version.py patch            # 递增修订号，也可用 minor 或 major
python scripts/bump_version.py 0.18.0           # 指定版本
```

## 项目结构

```text
TagHive/
├── src-ui/        # Vue 3 前端（src/ 下是 api、components、stores、views 等，tests/ 是前端测试）
├── src-tauri/     # Tauri 外壳（Rust）
├── src-python/    # Python Sidecar（app/ 下是 api、core、db、services，tests/ 是 pytest 测试）
├── scripts/       # 构建、开发与基准脚本
└── docs/          # 文档
```

## 文档

- [详细说明](docs/reference.md)：功能细节、操作约定、REST API 与 WebSocket 事件、数据一致性
- [界面布局说明](docs/ui-layout.html)：界面模块编号、职责与代码定位，用浏览器打开
