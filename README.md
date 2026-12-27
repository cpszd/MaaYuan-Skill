# MaaYuan Skill

让 AI Agent 通过本机的 [MaaYuan](https://github.com/syoius/MaaYuan)（代号鸢 / 如鸢的 MaaFramework 自动化助手）操作游戏。

装好后直接用自然语言提需求就行，比如「跑一下大号的日常和派遣」「打一下神秘洞窟左边」「按这份操作表打地宫 60」「给这队按作业装好星石」。Agent 会自己去查现成任务、搜作业、编队、装星石、看屏幕点按钮，遇到卡住也会查日志排错。

这个文件是给人看的，Agent 实际读的是 [`SKILL.md`](SKILL.md) 和 [`references/`](references/)。

**快速跳转**：[能做什么](#能做什么) · [环境与适用范围](#环境与适用范围) · [安装](#安装) · [首次配置](#首次配置) · [白名单与沙箱](#白名单与沙箱) · [搭配定时任务](#搭配定时任务) · [数据存哪](#数据存哪) · [注意事项](#注意事项) · [安全与免责](#安全与免责)

## 能做什么

| 你想干嘛 | Skill 会做什么 | 可以直接对 Agent 说 |
|---|---|---|
| 跑日常与多号任务 | 调 MaaYuan 现成任务（日常、派遣、6-24、历练、活动等），支持切号登录和临时改选项 | 「跑一下大号的日常和派遣」 |
| 抄作业与自动编队 | 去作业站搜作业、核对练度和命盘、导入作业并自动编队；也能把攻略操作表编译成 V3 作业 | 「找一份能打神秘洞窟左边的作业开打」 |
| 自动装星石 | 按作业要求或你指定的主星/辅星装好，并逐个节点核对 | 「按刚才那份作业给这队装好星石」 |
| 打音游活动 | 自动选乐器、演奏、翻下一首，会打建鼓和阮（只支持 MuMu 模拟器） | 「把音游剩下的几首打了」 |
| 新关卡探路 | 遇到 MaaYuan 还没做的活动或关卡，先 OCR/截屏探路，走通后存成本机 pipeline 以后直接跑 | 「进这个活动关试试，跑通后存成流程」 |
| 记笔记与修小毛病 | 把你的账号信息、练度短板和跑通的办法记在本机；自带一批 MaaYuan 常见小问题的修复补丁 | 「记住大号切号前三位是 xxx，以后默认跑大号」 |

## 环境与适用范围

- **系统与模拟器**：Windows，安卓模拟器（如 MuMu 等）需设为 **720×1280 竖屏**。
- **MaaYuan**：实测版本 **v2.5.1+**。使用前先在 **MaaYuan 界面里成功连过一次模拟器**，Skill 会直接读取它保存好的 ADB 配置。
- **区服与语言**：主要在**简体中文界面**下实测（代号鸢港服 / 如鸢官服）。繁体中文 / 台服有部分节点和模板没测全，可能会认不准。
- **Python 3**：系统里装任意 Python 3 就行。`scripts/` 下直接运行的脚本只用 Python 标准库，不需要 `pip install` 任何包，源码很短，方便自己审查；真正跑识别和点击的部分（后台 daemon、音游的 `rhythm_core.py`）会自动用 MaaYuan 自带的 Python。
- **AI Agent**：支持 `SKILL.md` 的 Agent，或者任何能读本地文件、跑终端命令的 Agent 都可以。

### 可选插件（不装也能正常用）

- **小红书 MCP**（如 [xiaohongshu-mcp](https://github.com/xpzouying/xiaohongshu-mcp)，服务名注册为 `xiaohongshu`）：装了之后 Agent 可以自己搜图文攻略、翻评论区避坑。
  - **建议用小号登录**，免得触发风控影响主号。本 Skill 只会用来搜索笔记、看正文图片和读评论区，**不会**点赞、评论、收藏、发帖或关注（规则见 [`references/guides.md`](references/guides.md)）。
  - 不装也没关系，Agent 会先去作业站找；真需要新攻略时，直接把攻略截图或分享链接发给它一样能编译回合表。
- **YuanHub 连接码**：用来同步云端练度、查活动日历，或者在一个 MaaYuan 实例切多个号时分开同步。不配的话练度扫一遍存在本地就行，不影响其他功能。

## 安装

### 支持 Skill 目录的 Agent

直接把仓库克隆到 Agent 的 skills 目录里，**目录名写成 `maayuan`**（确保里面直接能看到 `SKILL.md`）：

```powershell
git clone https://github.com/cpszd/MaaYuan-Skill.git "$env:USERPROFILE\.agents\skills\maayuan"
```

如果是点页面上的 Download ZIP 下载的，解压后会叫 `MaaYuan-Skill-main`，把文件夹改名成 `maayuan` 再放进下面任一目录就行：

| 目录类型 | 路径 |
|---|---|
| 通用目录（多数支持 Agent Skills 规范的工具） | `%USERPROFILE%\.agents\skills\maayuan\` |
| 各工具自己的用户目录（按你用的工具选） | 如 `%USERPROFILE%\.claude\skills\maayuan\`、`%USERPROFILE%\.codex\skills\maayuan\` 等 |
| 单个项目专用 | `<项目目录>\.<agent>\skills\maayuan\` |

放好后重启 Agent 或刷新一下技能列表，能看到 `maayuan` 就装好了。

<details>
<summary>本机装了多个 Agent？用目录联接共用同一份源码</summary>

只保留一份 `maayuan` 文件夹，在 PowerShell 里用 `mklink /J` 挂到各个工具的 skills 目录（不用管理员权限），改一处全部同步：

```powershell
cmd /c mklink /J "$env:USERPROFILE\.agents\skills\maayuan" "D:\你的路径\maayuan"
```

不要用 Git Bash 的 `ln -s`，它在 Windows 下通常会直接复制整个文件夹，不会建链接。

</details>

### 不支持 Skill 目录的 Agent

只要 Agent 能读文件、跑命令行，把下面这段加到它的全局规则文件里（比如 `AGENTS.md`、`GEMINI.md` 或编辑器 Rules，路径换成你本机的）：

```markdown
## 代号鸢 / MaaYuan
当我要求在代号鸢（如鸢）里做任何事时，先完整阅读 `D:/你的路径/maayuan/SKILL.md` 并严格按它执行。
里面引用的 `references/*.md` 都相对于 `D:/你的路径/maayuan/`。
操作命令统一用 `python D:/你的路径/maayuan/scripts/maa.py`（以及同目录的 `copilot.py`、`xingshi.py`、`rhythm.py`、`hub_token.py`）。
```

## 首次配置

装好直接让 Agent 干活就行，它发现没配置会问你 MaaYuan 装在哪，然后自己初始化。也可以直接开口让它配好：

> 对你的 Agent 说：
> 「帮我初始化一下 maayuan skill，我的 MaaYuan 装在 `D:\你的\MaaYuan`，顺便看看模拟器连上了没。」

想自己先在终端里试一下的话：

```powershell
python <skill目录>/scripts/maa.py setup "D:\你的\MaaYuan"
python <skill目录>/scripts/maa.py status
```

第一次跑会拉起后台 daemon，大概要等 8 秒。看到 `设备: (720, 1280) 已连接` 就通了。

如果没自动读到 ADB，或者换了模拟器端口，手动传一下参数：

```powershell
python <skill目录>/scripts/maa.py setup "D:\你的\MaaYuan" --adb-path "D:\...\adb.exe" --serial 127.0.0.1:16384
python <skill目录>/scripts/maa.py connect
```

以后只是换了端口，不用重填 MaaYuan 目录，直接 `maa.py setup --serial <新地址>` 再 `maa.py connect` 即可。

## 白名单与沙箱

打一关或者盯着任务跑完，Agent 往往要连续调几十次脚本。[`SKILL.md`](SKILL.md) 里特意规定了所有命令都单条执行、直接以 `python` 开头、路径用 `/`、不拼 `&&` 或管道，就是为了方便配白名单。不配的话，每点一步都要人工点一次「允许」，体验会很差。

**如果 Agent 有命令白名单 / 自动批准**：
把 `python <skill目录>/scripts/`（按各自工具的语法，比如 `python D:/path/to/maayuan/scripts/*`）加进放行前缀。

**如果 Agent 默认跑在沙箱或无网环境里**：
需要放开下面几项权限，不然脚本会连不上：

| 权限 | 用来干嘛 | 什么时候需要 |
|---|---|---|
| 本机 `127.0.0.1:48765` | `maa.py` 和本机后台 daemon 通信 | 必需 |
| 启动后台进程 + 调用本机 ADB | 拉起 daemon、连接模拟器 | 必需 |
| `share.maayuan.top` | 搜索、下载作业站作业 | 抄作业时需要 |
| `api.yuanhug.cn`、`api-hub.maayuan.com` | 同步练度、查活动日历 | 用 YuanHub 时需要 |

## 搭配定时任务

这个 Skill 本身**不带定时调度器**。如果你想每天定时清日常，或者本来就在用 MaaYuan 配置实例跑定时任务、但老被偶发的卡死和失败打断，可以用下面两种办法。

### 1. 直接用 Agent 自带的定时任务

适合清体力、收派遣这类短流程。如果用的 Agent 支持 Cron / 定时自动化，直接让它建一个：

> 对你的 Agent 说：
> 「帮我建个每天定时跑的任务：用 maayuan skill 检查模拟器状态，跑完大号的日常和派遣后汇报结果。遇到花白金币、二级密码或者卡死，直接停下来告诉我，别乱点。」

记得先配好上面的命令白名单，不然半夜跑起来会卡在弹窗等你点批准；时间也尽量错开你手动开 MaaYuan 的时段。

### 2. 外层脚本定时跑 + 卡死才叫 AI 救场（省 Token）

平时把多号日常、派遣、历练、活动一整套任务配在 MaaYuan 实例里定时跑，难免偶尔遇到陌生弹窗、断网或识别卡住，整个队列就断在半路没人管。可要是全程让 AI Agent 盯着跑，顺风局根本用不上 AI，光 Token 就花掉一大笔。

折中的办法很简单：**正常跑的时候纯用脚本（0 Token），真的失败或卡死了才叫 AI 出来善后**。

```text
系统计划任务定时启动
  └─ 外层 Python 脚本读 MaaYuan 实例配置，依次调 maa.py 跑完（0 Token）
       ├─ 一切正常 → 结束
       └─ 失败 / 超时 / 卡死 → 抓 maa.py log + ocr 唤醒 Agent 救场 → 处理完从断点续跑
```

具体做起来就四步：
1. 任务和选项照常在 MaaYuan 界面里勾好，配置还是归 MaaYuan 自己管。
2. 用 Windows 任务计划程序定时跑一个小 Python 脚本，读取 MaaYuan 目录下的 `config/config.json` 和 `interface.json`，顺序调用 `maa.py run --bg` 和 `maa.py watch --stall` 跑队列。
3. 只要不出错，全程不碰大模型。只有遇到失败、超时或疑似卡死，脚本才抓下当时的日志和屏幕文字，用你所用 Agent 的命令行唤醒、本地 API 或通知入口拉起一次会话，让它按 `SKILL.md` 关弹窗、重连或重新进关。
4. Agent 把异常清掉之后，脚本从断掉的那个任务接着跑完剩下的。

不用自己从头写脚本，直接让支持外部唤醒或定时任务的 Agent 照着你当前环境帮你搭就行：

> 对你的 Agent 说：
> 「结合 maayuan skill，帮我写个外层 Python 调度脚本并配好 Windows 计划任务：直接读我 MaaYuan 指定实例的配置，正常情况用 `maa.py` 顺序跑完（不耗 Token）；只有失败、超时或疑似卡死时，抓 `maa.py log` 和 `maa.py ocr` 唤醒你来救场，处理完再从断点继续跑完剩余任务。」

## 数据存哪

### Skill 目录结构

```text
maayuan/
├── SKILL.md          # 给 Agent 看的操作手册和红线
├── README.md         # 本说明
├── scripts/
│   ├── maa.py        # daemon 管理、跑任务、OCR、点击、截图、记笔记
│   ├── copilot.py    # 搜/导作业、编译操作表、查练度、手操辅助
│   ├── xingshi.py    # 自动装星石与核对
│   ├── rhythm.py     # 音游自动演奏（识别和敲击在 rhythm_core.py，只支持 MuMu）
│   └── hub_token.py  # （可选）多号 YuanHub 连接码、拉练度、活动日历
├── bundle/           # 自带的 MaaYuan 常见问题修复补丁和模板
└── references/       # 抄作业、星石、搜攻略、写 pipeline 和限时活动参考
```

### 你的个人数据

个人配置、笔记和日志全部存在 `C:\Users\<你>\.maa-skill\`（可通过环境变量 `MAA_SKILL_HOME` 改位置），和 Skill 目录分开。更新 Skill 不会冲掉你的东西，把 Skill 分享给别人也不会带走你的账号信息。本机多个 Agent 共用这一份数据和同一个 daemon（端口 `48765`），在一个 Agent 里记的笔记，换另一个也能直接读到。

| 文件 / 目录 | 存了什么 |
|---|---|
| `config.json` | MaaYuan 路径、ADB 配置、本地练度登记 |
| `notes.md` | Agent 攒下来的本机经验（账号对应、练度短板、跑通的配方、你的偏好），随时可以自己打开改 |
| `bundle/` | 只在你这台机器生效的自建流程和节点覆盖 |
| `copilot/` | 下载的作业和编译好的回合表 |
| `hub_tokens.json` | 各游戏号的 YuanHub 连接码（用 `hub_token.py` 才会有） |
| `log/`、`agent.log`、`daemon.log` | MaaFramework 和 daemon 日志 |

资源按 `MaaYuan 原版` → `Skill 自带 bundle/` → `~/.maa-skill/bundle/` 的顺序加载，后面的会覆盖前面的同名节点，不会改 MaaYuan 目录里的原文件。

## 注意事项

- **别两边同时抢模拟器**：Skill 在跑任务的时候，不要在 MaaYuan 界面或另一个 Agent 里同时操作。动手前可以跑一下 `maa.py status` 看当前是不是空闲。
- **涉及消费和账号会先问你**：花白金币、抽卡、出售分解、改账号设置前，Agent 会停下来确认；买东西弹出「输入二级密码」时会停在密码框等你自己输。
- **不改命盘，星石会跨人借**：命盘消耗道具，缺命盘只会问你自己改还是换作业；装星石（`xingshi.py`）按作业要求装，队伍外密探身上的星石会被直接借过来。
- **MaaYuan 更新之后**：
  - 导入过的作业写在 MaaYuan 作业目录里，更新后如果清空了，让 Agent 重导一遍就行。
  - Skill 自带的 `bundle/pipeline/fix-*.json` 是针对 MaaYuan 已知 bug 的临时修复，列表见 [`bundle/README.md`](bundle/README.md)；官方修好了删掉对应文件再 `maa.py reload` 即可。
  - 用过 `hub_token.py patch` 给单实例多号分填连接码的话，它改过 MaaYuan 的 `interface.json`（改前会留备份），MaaYuan 更新后会覆盖掉，重跑一次 `hub_token.py patch` 就行。如果想让 MaaYuan 界面自己跑任务也吃到 Skill 的修复补丁，方法见 [`references/maayuan.md`](references/maayuan.md)。

> MaaYuan 更新后，可以直接对你的 Agent 说：
> 「MaaYuan 刚更新了，帮我看看 `bundle/` 里的修复补丁哪些官方已经修好可以删掉，顺便检查下之前导的作业还在不在。」

## 安全与免责

- 纯本地运行，客户端脚本只有 Python 3 标准库，没有隐藏二进制，代码可以直接翻看。
- 除作业站（`share.maayuan.top`），以及你**自己配了连接码后**访问 YuanHub（`api.yuanhug.cn` / `api-hub.maayuan.com`）外，脚本不连任何外部服务。小红书 MCP 若自行启用，网络请求由该 MCP 服务自身发出。
- 本项目不是游戏官方项目，使用自动化工具存在风险，请自行判断并承担后果。

## 开源协议

[MIT License](LICENSE)。`bundle/` 里的修复补丁基于 [MaaYuan](https://github.com/syoius/MaaYuan) 原版资源编写。
