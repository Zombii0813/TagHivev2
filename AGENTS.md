# TagHive - AGENTS.md

本文件为 Codex (Codex.ai/code) 在本仓库中工作时提供指导。

## 项目概述

TagHive 是一款基于标签的桌面文件管理工具。

- **Tauri 2.0（Rust）**：外壳层，负责窗口、原生 OS 调用，以 sidecar 方式管理 Python 子进程
- **Vue 3 + TypeScript**：前端，开发期监听 `:5173`，Vite 把 `/api` 与 `/socket.io` 代理到 sidecar
- **Python FastAPI**：后端 sidecar，监听 `127.0.0.1:8721`（`TAGHIVE_PORT` 控制，Rust 端自动避让占用端口），独占 SQLite 数据库与文件扫描

功能行为、接口与数据一致性的细节见 `docs/reference.md`，媒体库的设计与取舍见 `plan/feature-media-library-1.md`。

## 关键约束

### 通用

- 新增接口的路径前缀必须是 `/api`，否则 Vite 代理与生产路由都会失配
- 文件名搜索用 FTS5 虚拟表 `files_fts`，由数据库触发器维护；写文件元数据时走 ORM，不直写 FTS 表
- 标签按 `workspace` 隔离（为空的是全局标签），同一父标签下名称唯一，子标签与父标签同属一个作用域；删除父标签要处理子标签（全部删除或层级提升）
- 新增的后台任务必须能被 taskkill/SIGTERM 强杀，或自行响应父进程退出（关窗时 Rust 端不等 sidecar 退出，`src-python/app/utils/parent_watch.py` 兜底）

### 浏览维度与媒体库

- 浏览维度是 `facet_kind` 非空的顶级标签，取值是它的直接子标签，只有一层；两者都是全局标签，维度本身不能加给文件。新建维度一律是 `category`
- 媒体库只是标签的浏览视图，不属于任何工作区，也不是浏览模式。文件与取值的关系只存在 `file_tags`，库与维度的关系只存在 `media_library_facets`，不另存副本
- 给文件加标签一律经过 `Repo.attach_tags`、`attach_tags_to_files`：拦截维度、替换不可交叉维度（`facet_multi` 为假）下原有的取值都在这里，不另写；只有读入数据包用 `attach_tag_pairs`，取舍在合并时已定好。合并标签、挪父级、切换 `facet_multi` 这些结构性操作不删已有关联
- 删除媒体库的规则只写在 `Repo.plan_media_library_deletion`（范围判定复用 `_scope_ids_select`）：`Repo.delete_media_library` 与删除预览接口都按它算出的同一份计划，改规则时只改这里
- 工作区视角（含全局视图）不显示维度与取值，媒体库视角只显示当前库的。过滤只在显示层做（`tagStore.libraryTagIds`、`workspaceTagTree`、`withoutLibraryTags`），不裁剪 `tagStore` 的标签树；工作区里整体替换文件标签时，把文件原有的维度取值并回去
- 媒体库视角下点标签树不改变文件区，按取值筛选只走交叉筛选条
- 应用内移动、删除目录时，在同一事务里改写媒体库的范围目录（`Repo.relocate_library_roots`、`drop_library_roots_within`），提交后发 `libraries_changed` 事件

### 工作区数据包

- 标签数据的随身副本是 `<工作区>/.taghive.thepack` 一个文件，图片也在里面；保存只在末尾追加，不整个重写（图片可能有几个 GB），规则见 `docs/reference.md` 的「工作区数据包」。标签、媒体库、文件媒体信息新增需要随工作区带走的字段时，`pack_state.py` 的读出、清洗、合并与 `pack_apply.py` 的写回一起改，并提高 `pack_format.FORMAT_VERSION`（旧版本会丢掉不认识的字段再写回去）
- 数据包的内容来自外部，进数据库前必须经过 `pack_state.clean_state`；`pack_format._KEY` 不能换，换了已有的数据包全部读不出来
- 数据包里没有某个文件的记录，不代表它的标签被清空；清空是一条空记录，文件不在了是带 `missing` 的记录，挪走了的再带 `to`。应用内移动文件要改原来那一行的 `path`（`files_pack_moved` 触发器据此登记去向），不能删了重建。改合并规则后要跑 `tests/test_workspace_pack*.py`，其中有随机多机测试
- 用户在应用里删文件走 `Repo.delete_files(..., by_user=True)`，否则它的标签会跑到另一份相同的文件上；把一个标签并进另一个后要调 `Repo.note_merged_tag`，否则不在本机的文件会丢标签
- 删除文件只删 `files` 的行，关联靠外键级联：`files_pack_lost` 触发器要在那一刻读到标签，先删关联会让文件回来时标签丢失。用原生 SQL 或 Core 改标签、又不算用户改动时，要把 `changed_at` 保持原值
- 后台保存靠 `tag_data_generation()` 发现改动：新增存标签数据的表时，要加进 `db/session.py` 的 `_TAG_DATA_TABLES`，否则改了不会存进工作区

## 界面

- 修改界面前先看 [界面布局说明](docs/ui-layout.html)，按固定的模块编号定位涉及区域
- 布局、显示条件或职责变化时，改命名源 `scripts/ui_module_registry.py`，再在项目根目录运行 `src-python/.venv/Scripts/python.exe scripts/build_ui_layout.py` 重新生成。`docs/ui-layout.html` 是生成文档，不手改；已有的模块编号不变
- 界面文案保持简短：只说发生了什么、需要做什么，不写客套话（「请您」「非常抱歉」「温馨提示」），不重复标题与上下文；不可逆操作的确认文案必须写明后果

## 常用命令

```bash
cargo tauri dev                  # 项目根目录执行；自动拉起 sidecar 与前端 dev server

cd src-python
uv sync                          # 同步依赖，首次执行创建 src-python/.venv
uv run python -m app.main        # 仅启动 sidecar
uv run pytest                    # 全部测试；可接 tests/test_repo_tags.py 或 -k "test_name"
uv add <package>                 # 新增依赖，开发依赖加 --dev

cd src-ui
npm run dev                      # dev server，端口 5173（strictPort）
npm run build                    # vue-tsc 类型检查 + Vite 构建，输出至 src-ui/dist/
npm run test:review              # 审查回归测试
npm run test:library             # 媒体库测试
```

## 开发规范

- Python 的函数与类定义须有中文注释，统一为 Google 规范
- 每一次更新代码后，提供 Git 提交信息，由用户进行审核
  - 格式：`[<type>] <subject>`，`type` 为 feat、fix、docs、style、refactor 等，例如 `[feat] 添加日志输出功能`
  - 只写一行；涉及多个功能就分多个提交
- 更新代码同时，检查文档是否需要同步，按内容分到两处：
  - `README.md` 面向用户，只写项目介绍、使用须知、开发与构建说明。只有这些变化才改它：新增或移除一项功能、环境要求、安装/运行/构建/测试命令、配置项、目录结构，以及用户必须知道的行为变化（丢数据、不兼容、不可回退这一类）
  - 功能的具体行为、交互细节、接口字段与返回码、数据库迁移、边界情况写进 `docs/reference.md`，不写进 README
  - 改 README 时改写已有的句子，不在句尾追加从句；一项功能一句话；不写实现细节、修复过程、测试数量与基准数字
  - 没有上述变化就不动 README；拿不准该不该写时写进 `docs/reference.md`
- 本文件只写不看代码就会做错的约束，每条一两句；接口字段、返回值与界面细节写进 `docs/reference.md`
- 变更应用版本号时，以下三处保持一致（发布版本号）：
  - `src-tauri/tauri.conf.json` 的 `version`（决定安装包版本）
  - `src-tauri/Cargo.toml` 的 `version`（改后需 `cargo check` 或 `cargo build` 更新 `Cargo.lock`）
  - `src-python/pyproject.toml` 的 `version`
  - 版本号与对应代码改动放进同一个提交；一批变更时放在最后一个提交，或单列 `[chore] bump version to x.y.z` 收尾
  - `src-ui/package.json` 与 `src-python/app/main.py` 的 `version` 不是发布版本号，可以不同步
