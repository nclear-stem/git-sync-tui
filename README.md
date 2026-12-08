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
- **FETCH 并发拉取**：递归发现当前目录下所有有效 Git 仓库（自动跳过 `node_modules` / `.venv` / 构建目录与失效 worktree），实时解析 `git --progress` 进度条，异常/失败项自动置顶，支持 `pull` / `ff-only` / `fetch` 三种模式。
- **PUSH 手动确认推送**：绝不自动推送；启动时自动检测本机 `gh` / `git` / SSH 登录状态，支持 `Space` 多选勾选、`Enter` 二次确认推到 `main`、`d` 预演 `dry-run`、以及有未提交修改时按 `c` 内联 `commit + push`。在 macOS 上当检测到 `gh` 已登录时，自动为 HTTPS 推送临时绑定 `gh auth git-credential`，避免旧 Keychain 凭据冲突（不修改全局 `~/.gitconfig`）。
- **视觉美学**：参考 ASCII Magic `coverage-report` 的 GitHub Dark 24-bit TrueColor 配色与圆角表格排版，支持中英文路径宽字符精确对齐与终端窗口实时缩放。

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
git-sync --fetch              # 直达 FETCH（pull）
git-sync --ff-only            # 直达 FETCH（pull --ff-only，推荐防并发 merge 冲突）
git-sync --fetch-only         # 直达 FETCH（仅 fetch 云端元数据，不改本地文件）
git-sync --push               # 直达 PUSH 手动勾选推送界面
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
| `Enter` / `Space` / `l` | 打开当前仓库的日志与新增 commit 详情面板（面板内按 `r` / `f` 可单独操作） |
| `s` | 切换排序：`status ▲`（失败/警告置顶）→ `name ▲` → `delta ▼` → `time ▼` |
| `Tab` 或 `1`-`5` | 过滤：`all` / `updated` / `failed` / `warn` / `dirty` |
| `/` | 实时搜索仓库名、分支或状态（`Enter` 确认，`Esc` 清空） |
| `m` | 切换模式：`pull` → `ff-only` → `fetch` |
| `r` / `R` / `f` | 重跑全部 / 仅重试失败项 / 全量 fetch-only |
| `b` / `Esc` | 返回模式选择主页 |
| `q` / `Ctrl+C` | 安全中止后台任务并退出（有失败项返回退出码 `1`） |

### PUSH 界面（本地 → GitHub `main`）
| 按键 | 功能 |
|---|---|
| `↑` / `↓`、`j` / `k`、`PgUp` / `PgDn` | 列表移动与翻页 |
| `Space` / `a` | 多选勾选 `[✓]` / 清空勾选（未勾选时针对当前高亮仓库） |
| `Enter` | 打开 **Push 确认框**（框内 `Enter`/`y` 推送到 `main`，`d` 跑 `dry-run`，`c` 输入 commit msg 先提交再推，`Esc` 取消） |
| `l` | 查看当前仓库的 remote、未推送 commits、脏文件列表与 push 输出日志 |
| `s` | 切换排序：`ready ▲`（异常/领先/脏文件/本人仓库置顶）→ `name ▲` → `ahead ▼` → `dirty ▼` |
| `Tab` 或 `1`-`5` | 过滤：`all` / `mine`（本人仓库）/ `ready` / `ahead` / `dirty` |
| `/` / `r` | 实时搜索 / 刷新登录状态与 ahead/dirty |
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
