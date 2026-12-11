# git-sync-tui

<p align="center">
  <strong>Coverage-report 风格的本地 Git / GitHub 并发同步与手动推送 TUI 工具</strong><br/>
  Zero-dependency Python 3 TUI for concurrent <strong>FETCH / PULL</strong> and selective <strong>PUSH → main</strong> on macOS &amp; Linux.
</p>

<p align="center">
  <img src="assets/preview-fetch.png" alt="git-sync-tui FETCH running screenshot" width="820" />
</p>

---

## 特性亮点 / Features

- **零第三方依赖、免 `pip`**：100% Python 标准库（兼容 Python 3.8+），彻底避开 macOS / Linux PEP 668 限制；通过 `python3 -B` 启动，不产生 `__pycache__` / `.pyc` 缓存。
- **跨平台通用**：开箱支持 **macOS（Apple Silicon / Intel）** 与 **Linux（Ubuntu / Debian / Arch / Fedora / WSL2）**，`sync.sh` 自动解析软链，可直接软链到 `/usr/local/bin`。
- **一体化双模式入口（`FETCH` / `PUSH`）**：启动后在模式选择主页一键切换，也可随时按 `b` 返回主菜单互切。
- **FETCH 单选 / 多选 / 全量（非阻塞并发）**：进入 FETCH 后**不再强制全局拉取等待**；移动光标按 `Enter` 即可单选拉取指定仓库，`Space` 可勾选多个批量拉取，也可按 `a` 一键全量同步。后台采用常驻并发队列，某个仓库正在拉取时可继续自由选中下一个仓库入队，支持 `pull` / `ff-only` / `fetch` 三种模式。
- **PUSH 单选 / 多选确认推送（非阻塞并发）**：绝不自动推送；启动时自动检测本机 `gh` / `git` / SSH 登录状态，光标单选或 `Space` 多选后按 `Enter` 弹出确认框推到 `main`（推完前也可直接操作下一个仓库入队），支持 `d` 预演 `dry-run` 与 `c` 内联 `commit + push`。双账号环境下，本人 `gh` 账号仓库自动绑定 `gh auth git-credential`，其他 owner 仓库保留系统 credential helper 并将 `gh` 作为回退。
- **快速模糊搜索（Quick Search）**：FETCH 与 PUSH 界面顶部均内置醒目的 `[/] Quick Search` 搜索栏，按 `/` 或 `Ctrl+F` 即可实时搜索任意仓库（支持多关键词如 `dsh mac` 与模糊子序列如 `gstui`，自动按匹配度置顶并以黄色加粗高亮命中字符）；输入过程中可直接按 `↑`/`↓` 选目标、`Tab` 勾选多选、`Ctrl+U` 清空、`Enter` 锁定目标。
- **10 格分格进度条**：全部进度条采用一格一格共 10 格的分格可视化设计（`█ ▒ ░`，每格 10%，支持进行中半亮过渡格 `▒`），进度层次清晰直观。
- **毛玻璃透明适配 + 视觉美学**：默认完全透明背景（不输出任何不透明 RGB 背景色块，进入备选屏幕前重置默认背景色 `49`），在 Ghostty / iTerm2 / WezTerm / Kitty / Warp / macOS 终端等毛玻璃透明终端下原生透出背景模糊质感；选中项改用浮动圆角聚焦框与高亮前景色呈现（如需传统深色实心底色可加 `--solid-bg`）。参考 ASCII Magic `coverage-report` 配色与圆角排版，支持中英文路径宽字符精确对齐与窗口实时缩放。

---

## 界面预览 / Screenshots

### 1. 模式选择主页（启动默认）
后台自动扫描所有仓库并检测本机 `gh` / `git` 登录状态，按 `↑`/`↓`（或 `1`/`2`）选择进入 **FETCH** 或 **PUSH**：

<p align="center">
  <img src="assets/preview-menu.png" alt="git-sync-tui mode selector menu" width="820" />
</p>

### 2. PUSH 手动选择与确认弹窗
手动高亮或 `Space` 勾选目标仓库，按 `Enter` 弹出确认框查看未推送 commits、风险提示，支持 `Enter` 确认推送到 `main`、`d` 预检 `dry-run`、`c` 先提交脏文件再推：

<p align="center">
  <img src="assets/preview-push.png" alt="git-sync-tui push confirmation modal" width="820" />
</p>

---

## 快速开始 / Quick Start

### 安装（克隆到任意 Mac / Linux）

```bash
git clone https://github.com/nclear-stem/git-sync-tui.git
cd git-sync-tui
```

推荐配置一个全局软链或 Shell 别名，之后在**任意多仓库目录**下直接输入 `git-sync` 即可启动：

```bash
# 方式 A：软链到 PATH（macOS / Linux 通用）
ln -s "$(pwd)/sync.sh" /usr/local/bin/git-sync

# 方式 B：写入 ~/.zshrc 或 ~/.bashrc
alias git-sync="$HOME/git-sync-tui/sync.sh"
```

### 运行示例

```bash
# 在多仓库根目录下启动，进入 [1] FETCH / [2] PUSH 模式选择主页
git-sync

# 命令行直达指定功能
git-sync --fetch              # 直达 FETCH 界面（按 Enter 单选拉取，按 a 全量同步）
git-sync --fetch --all        # 直达 FETCH 并立即全量并发同步全部仓库
git-sync --ff-only            # 直达 FETCH（pull --ff-only 模式，防并发 merge 冲突）
git-sync --fetch-only         # 直达 FETCH（仅 fetch 云端元数据，不改本地文件）
git-sync --push               # 直达 PUSH 单选/多选推送界面
git-sync --push --mine        # 直达 PUSH 并仅显示当前 gh 登录账号名下的仓库

# 指定目标目录或单个仓库
git-sync /path/to/your/repos
git-sync /path/to/single-repo --push

# 非交互静态表格输出（适合管道 / CI / 终端不支持 TrueColor 时可加 --no-color）
git-sync --static --scan-only
JOBS=8 git-sync --ff-only --static
```

---

## 快捷键一览 / Keybindings

### 模式选择主页（Menu）
| 按键 | 功能 |
|---|---|
| `↑` / `↓`、`j` / `k`、`Tab` | 在 `[1] FETCH` 与 `[2] PUSH` 之间切换 |
| `Enter` / `Space` | 进入选中的功能界面 |
| `1` / `f` | 直接进入 **FETCH** 界面 |
| `2` / `p` | 直接进入 **PUSH** 界面 |
| `r` | 重新扫描工作区与登录状态 |
| `q` / `Ctrl+C` | 退出 |

### FETCH 界面（云端 → 本地）
| 按键 | 功能 |
|---|---|
| `↑` / `↓`、`j` / `k`、`PgUp` / `PgDn`、`g` / `G` | 列表移动与翻页 |
| `Enter` | 拉取当前高亮的**单个仓库**（或所有 `[✓]` 勾选仓库），非阻塞并发入队 |
| `Space` / `x` | 多选勾选 `[✓]` / 清空勾选 |
| `f` | 对当前单个/勾选仓库执行 `fetch-only`（不改动本地工作区） |
| `a` | 拉取**全部**当前可见仓库（需要全局批量同步时手动触发） |
| `l` | 打开当前仓库的日志与新增 commit 详情面板（面板内 `Enter`/`r` 重拉，`f` 仅 fetch） |
| `m` | 切换模式：`pull` → `ff-only` → `fetch` |
| `s` | 切换排序：`status ▲`（失败/进行中/更新置顶）→ `name ▲` → `delta ▼` → `time ▼` |
| `Tab` 或 `1`-`5` | 过滤：`all` / `updated` / `failed` / `warn` / `dirty` |
| `/` 或 `Ctrl+F` | 顶部快速模糊搜索（支持多词/子序列，搜索中直接 `↑↓` 选目标、`Tab` 勾选、`Ctrl+U` 清空、`Enter` 应用、`Esc` 退出） |
| `R` / `r` | 仅重试失败项 / 刷新仓库列表状态 |
| `b` / `Esc` | 返回模式选择主页（可在后台任务执行时随时切回） |
| `q` / `Ctrl+C` | 安全中止后台任务并退出（有失败项返回退出码 `1`） |

### PUSH 界面（本地 → GitHub `main`）
| 按键 | 功能 |
|---|---|
| `↑` / `↓`、`j` / `k`、`PgUp` / `PgDn` | 列表移动与翻页 |
| `Space` / `x` | 多选勾选 `[✓]` / 清空勾选（未勾选时针对当前高亮单个仓库） |
| `Enter` | 打开 **Push 确认框**（框内 `Enter`/`y` 非阻塞并发推送到 `main`，`d` 跑 `dry-run`，`c` 输入 commit msg 先提交再推，`Esc` 取消） |
| `l` | 查看当前仓库的 remote、未推送 commits、脏文件列表与 push 输出日志 |
| `R` / `r` | 重试失败仓库 / 刷新登录状态与 ahead/dirty |
| `s` | 切换排序：`ready ▲`（异常/领先/脏文件/本人仓库置顶）→ `name ▲` → `ahead ▼` → `dirty ▼` |
| `Tab` 或 `1`-`5` | 过滤：`all` / `mine`（本人仓库）/ `ready` / `ahead` / `dirty` |
| `/` 或 `Ctrl+F` | 顶部快速模糊搜索（支持多词/子序列，搜索中直接 `↑↓` 选目标、`Tab` 勾选、`Ctrl+U` 清空、`Enter` 应用、`Esc` 退出） |
| `b` / `Esc` | 返回模式选择主页 |
| `q` / `Ctrl+C` | 退出 |

---

## 环境要求 / Requirements

- **OS**: macOS 或 Linux（Windows 可在 WSL2 下运行）
- **Python**: `python3 >= 3.8`（无需任何第三方库）
- **Git**: `git >= 2.11`
- **认证（Push 用）**：已登录 [GitHub CLI (`gh auth login`)](https://cli.github.com/) 或已配置 Git 凭据 / SSH 密钥

## 运行测试 / Tests

```bash
python3 -B -m unittest discover -s . -v
```

## 目录结构

```text
git-sync-tui/
├── sync.sh              # 可执行入口脚本（支持软链解析，python3 -B 无字节码缓存）
├── tui.py               # MENU <-> FETCH <-> PUSH 状态机主循环与 CLI 入口
├── core.py              # 共享 24-bit TrueColor Grid、仓库扫描与 gh/git 鉴权检测
├── fetch_engine.py      # 并发 pull / ff-only / fetch 与进度解析引擎
├── push_engine.py       # 手动选择推送、gh 凭据注入、可选 commit 与 dry-run 引擎
├── renderer.py          # coverage-report 风格渲染器（主页 + Fetch + Push + 弹窗）
├── test_git_sync.py     # 端到端 fetch / push 与三界面宽字符对齐单元测试
├── assets/              # 运行截图（preview-fetch.png / preview-menu.png / preview-push.png）
├── .gitignore
├── LICENSE
└── README.md
```

## License

[MIT](LICENSE)
