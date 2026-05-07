# Fish Exchange

> 如果你的 vibe coding 时间总是和 Bilibili 时间同步上涨，不如把它送进一个虚构交易所清算。

![Codex-first](https://img.shields.io/badge/Codex-first-0f766e?style=flat-square)
![macOS desktop verified](https://img.shields.io/badge/macOS-desktop%20verified-111827?style=flat-square)
![Local-only](https://img.shields.io/badge/local-only-f59e0b?style=flat-square)
![Tauri](https://img.shields.io/badge/Tauri-2.x-14b8a6?style=flat-square)
![License: MIT](https://img.shields.io/badge/License-MIT-2563eb?style=flat-square)

Fish Exchange 是一个把并行 Codex 空档时间做成交易所的荒诞 skill，也带一个桌面小窗 companion。

它会把你关注的 Codex 线程包装成一个假想交易大厅：

- 正在推进的工作会变成 `liquidity`
- 等待中的工作会扩大娱乐时间窗口
- 过期线程不会炸掉整块面板，只会挂出警告旗
- 空档时间会被包装成鱼票、纸面仓位和非常不严肃的交易建议

它想要呈现的感觉是：一个本来只是玩笑的小东西，不小心长成了还能用的控制台。

![Fish Exchange compact desktop window](assets/fish-exchange-compact.png)

## 为什么会有这个东西

大家常开玩笑说：

`vibe coding time = Douyin / Bilibili time`

Fish Exchange 就是把这个梗认真过头了。

它不假装空闲时间不存在，而是把它重新包装成一个恶搞交易终端。

- 被 watch 的线程会变成市场
- 子线程会变成资金流和热度
- 同步健康度会变成市场质量
- “我现在该不该刷 90 秒”会变成一个假的仓位管理问题

这不是一款戴着搞笑帽子的效率软件。

它是一个故意有点离谱、专门陪伴并行 Codex 工作的小副驾驶。

## 你会得到什么

- 一个可置顶的紧凑桌面小窗，用来显示当前市场
- 一个支持多线程的观察列表，并允许你指定一个主市场
- 支持从当前 Codex 线程一键同步
- 鱼票、成交簿、纸面仓位，以及纪律分
- 当关注线程过期或消失时，本地会出现市场警告
- 如果你不想开桌面壳，也可以退回浏览器仪表盘版本

## 这东西到底怎么玩

Fish Exchange 最好被理解成一个注意力市场，而不是一个效率看板。

它的真实输入是 Codex 线程活动，虚构输出则是一个判断“你现在能不能消失 30 秒还不被叫回去”的交易终端。

它的笑点分三层：

- 现实层：被 watch 的线程和它们下面的 child agents，才是真实信号源
- 市场层：应用把这些信号翻译成 `Liquidity`、`Volatility`、`Interrupt Risk` 和 `Mint Rate`
- 游戏层：这些市场数字再被包装成鱼票、假仓位，以及荒谬的交易建议

真正好笑的地方，不是“赢一局”，而是把原本有点心虚的摸鱼，重新包装成一套假的专业工作流。

你不再是在说“我在刷 Bilibili”，而是在说“市场刚打开一个 `1-3 分钟` 的 `clip` 窗口，我按仓位建议执行了”。

### 面板地图

- 顶部状态条：显示当前 `regime`、同步新鲜度、自动同步状态，以及 `compact / full` 模式
- 指标区：`Liquidity` 表示空档有多稳定，`Volatility` 表示盘面有多吵，`Interrupt Risk` 表示你多容易被工作拉回去，`Mint Rate` 表示鱼票印得有多快
- `Thread Board`：每个被 watch 的顶层线程都会变成一个市场；增删线程会改变整块盘面，而选中某一条更多是在切换主市场焦点
- `Strategy Desk`：把当前盘面翻译成人话建议，并给出推荐窗口、可持有时长、仓位大小，以及 1-3 个可交易的玩笑标的
- `Thread Finder`：让你搜标题或粘贴 thread id，然后把线程加入 watchlist 或切成焦点
- `Positions`：保存你的纸面交易，评估它们现在是否还安全，并允许你手动平仓，或者看它们自动结算
- 底部 ticker：相当于市场新闻带，会持续滚动同步事件、成交、警告和战报，让整套戏继续成立

### 这些操作会影响什么

- `SYNC`：刷新 Codex 状态，并给整块盘面重新定价
- `ADD CUR` / `WATCH`：把线程加入 watchlist，这会直接影响市场指标和策略建议
- 点击某条线程：切换焦点市场，主要改变标题区和主展示重点
- `DROP`：移除一个已关注线程，相当于缩小市场池
- `BUY`：消耗鱼票，开一笔纸面娱乐仓位
- `CLOSE`：立即结算该仓位，并把一条战报写进成交簿
- `BOOK / LOG` 和 `MINI / FULL`：只改变显示方式，不改变底层状态

### 推荐玩法循环

1. 往 watchlist 里加两到四个活跃的 Codex 线程。
2. 先让自动同步跑一会，让盘面判断现在到底是嘈杂还是稳定。
3. 在点任何交易按钮之前，先看 `regime` 和 `Strategy Desk`。
4. 按建议窗口开一笔小型假仓位，比如 `COMMENT-SCALP` 或 `BILI-CLIP`。
5. 观察当真实线程状态变化时，这个窗口是扩张、走平，还是直接塌掉。
6. 你可以手动平仓，也可以交给系统自动结算，再让它顺便给你的纪律打分。

如果盘面突然从 `CLIP` 掉到 `SCALP` 甚至 `NOPE`，那就说明这个玩笑落地得很成功。

因为你的真实工作变了，虚构市场也跟着恐慌，而你的娱乐仓位此时居然还要像正经交易台一样做风险管理。

## 当前支持情况

- Codex 本地线程观察列表：支持
- Tauri 紧凑小窗：已在 macOS 验证
- 浏览器仪表盘：支持
- 未签名本地 `.app`：已在 macOS 验证
- Windows / Linux 桌面版：尚未验证
- Claude Code 版本：暂未包含

## 安装

### 1. 放进你的 Codex Skills 目录

如果你想把它当作本地 Codex skill 使用，请把仓库克隆到 `SKILL.md` 位于仓库根目录的位置。

```bash
git clone https://github.com/Teddy-creator/Fish-Exchange.git ~/.codex/skills/fish-exchange
```

然后重启 Codex，或者开一个新线程，让技能列表刷新出来。

### 2. 运行要求

- Python 3.9+
- Node.js 20+
- Rust stable
- 如果你要用 Tauri 桌面壳，建议使用 macOS
- 需要能访问 `$CODEX_HOME` 下的 Codex 本地状态

目前没有额外的 Python 第三方依赖。

运行脚本只依赖 Python 标准库。

### 3. 初始化并打开

```bash
python3 scripts/fish_exchange.py init
python3 scripts/fish_exchange.py desktop-open
```

如果你更想用浏览器页面：

```bash
python3 scripts/fish_exchange.py serve --host 127.0.0.1 --port 8765
```

### 4. 可选：构建本地 App

```bash
python3 scripts/fish_exchange.py desktop-build --open
```

这会生成一个当前未签名的本地 macOS `.app`。

## 常用命令

```bash
python3 scripts/fish_exchange.py desktop-open
python3 scripts/fish_exchange.py desktop-status
python3 scripts/fish_exchange.py desktop-stop

python3 scripts/fish_exchange.py watch-thread --thread current --sync
python3 scripts/fish_exchange.py watch-thread --thread <thread-id> --sync
python3 scripts/fish_exchange.py select-thread --thread-id <thread-id>
python3 scripts/fish_exchange.py unwatch-thread --thread-id <thread-id>
python3 scripts/fish_exchange.py sync-watchlist
python3 scripts/fish_exchange.py watchlist-status

python3 scripts/fish_exchange.py desktop-build --open
```

如果你还想把真实的 Codex 子线程同步进面板，下面这些命令会比较有用：

```bash
python3 scripts/fish_exchange.py codex-sync --from-thread current
python3 scripts/fish_exchange.py codex-thread-payload --thread current
python3 scripts/fish_exchange.py codex-touch --external-id "<spawn id>" --note "正在回看测试输出"
```

## 它是怎么工作的

Fish Exchange 会读取本地 Codex 状态，再把它转换成一个虚构市场模型。

输入源：

- `$CODEX_HOME/state_5.sqlite`
- `$CODEX_HOME/session_index.jsonl`
- 本地 Codex 线程日志里推断出来的 rollout 活跃度

运行期账本：

- `$CODEX_HOME/fish-exchange/settings.json`
- `$CODEX_HOME/fish-exchange/current-session.json`
- `$CODEX_HOME/fish-exchange/events/*.jsonl`

关键点在于，这里的生命周期判断是启发式推断，不是精确事实。

例如：

- 已关闭的子线程 -> `done`
- 最近仍有活动的未关闭子线程 -> `running`
- 已经很久没动静但还没关闭的子线程 -> `waiting`

它是一个市场热度监控器，不是精确 ETA 引擎。

## 它不是什么

- 不是一个自动监控全部 Codex 线程的全局探针
- 不是一个精准的时间预测器
- 不是一个真的交易产品
- 不是一个通用效率优化器
- 也不是一个已经和 Claude Code 对齐的版本

## 稳定性说明

当前这个 Codex-first 版本已经包含：

- 更稳的观察列表同步
- 当被关注线程消失时，自动恢复选中线程
- 出问题时优先抛出警告，而不是直接硬崩
- compact 桌面版在 macOS 上的启动与 release 构建验证

## 冒烟检查

仓库里已经带了一个轻量的 GitHub Actions smoke workflow。

本地等价检查命令如下：

```bash
python3 -m py_compile scripts/fish_exchange.py
node --check web/app.js
npm ci --prefix desktop
cargo check --manifest-path desktop/src-tauri/Cargo.toml
```

## 仓库结构

```text
.
├── SKILL.md
├── agents/openai.yaml
├── scripts/fish_exchange.py
├── web/
├── desktop/
└── assets/
```

这个仓库故意保持得很小，这样这个玩笑项目才容易被真正发出去。

## 后续计划

- 已签名或更容易分发的桌面构建
- 更干净的发布打包流程
- 更像样一点的 GitHub 演示素材
- 未来可以再补一个 Claude Code 版本，但前提是 Codex 版先像样收尾

## 许可证

MIT
