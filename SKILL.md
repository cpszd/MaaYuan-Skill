---
name: maayuan
description: 通过本机 MaaYuan（代号鸢/如鸢 的 MaaFramework 自动化助手）操作游戏：跑 MaaYuan 已有任务（日常、派遣、6-24、历练、活动等），OCR 看屏幕、点击，为 MaaYuan 没有的功能（如挑战某个关卡）临时写 pipeline；抄作业（作业站搜作业、把攻略操作表编译成作业、自动编队）、打洞窟/白鹄/地宫、装星石、音游活动自动演奏、YuanHub 连接码、启动/登录游戏。用户要求在代号鸢/如鸢里做任何事时使用，即使没提游戏名，只说「跑一下日常」「打洞窟左边」「抄个作业」「装星石」「打音游」也用；不要用 computer use 截屏点桌面。
---

# MaaYuan 游戏操作

操作都走 `scripts/` 下的脚本（任意 python 3），首次调用会启动后台 daemon，约 8 秒。游戏竖屏 720x1280，所有坐标、roi 都按这个分辨率。

文档里的 `$M` / `$C` / `$X` 是简写，执行时写全：`python <skill目录>/scripts/maa.py`（`$C` = copilot.py 作业与战斗，`$X` = xingshi.py 装星石）。它们不是 shell 变量；路径用 `/`。一次只跑一条命令，直接以 `python` 开头，不用 `;`、`&&`、管道、换行拼接，也不用 `$()`：拼起来匹配不上白名单，每次都要用户手动批准。参数细节看 `<命令> -h`。

「后台运行」指命令退出时会通知你的后台执行（Claude Code 的 `run_in_background`）。没有的话用前台 `$M wait --timeout 90` 加 `$M log` 轮流看，代替 `watch`。

`$M status` 提示未配置时跑 `$M setup <MaaYuan目录>`（含 `interface.json` 的目录，不知道就问用户）。连不上设备就先让模拟器开起来，再 `$M connect`；换了端口跑 `$M setup --serial <地址>`（不用再给目录）再 `connect`。

## 可选服务
小红书 MCP 和 YuanHub 不是人人都用，没有也能选作业、打关、装星石。没有就直接走替代办法，不劝用户装，也不提连接码；用户主动说要用再配。

| 服务 | 怎么算有 | 没有时 |
|---|---|---|
| 小红书 MCP | 工具列表里有 `mcp__xiaohongshu__*`，而且调得通 | [guides.md](references/guides.md) 第 2 节 |
| YuanHub | `$M status` 里有 `YuanHub:` 一行 | 练度用百宝箱扫到本地（copilot.md 第 1 节）；活动日期看游戏活动页；任务的「同步到YuanHub」保持 No |

## 红线
- 花白金币、抽卡、出售或分解、改账号设置，先问用户。
- **买东西弹「输入二级密码」就停在密码框**，不点取消、不再动画面，告诉用户，等用户输完再接着跑。（误点锁着的辅星槽弹出来的除外，那个点「取消」。）
- 不改命盘（要消耗道具）：缺了告诉用户，让用户选自己改还是换作业。在已存的命盘方案之间切换可以；密探演练里的命盘免费，可以改。
- daemon 和模拟器是本机所有 agent 共用的：开工前 `$M status` 显示「运行中」而且不是你启动的，等它结束或问用户，不要 stop 别人的任务。MaaYuan 界面在跑任务时也不要操作。
- 不改 MaaYuan 目录里的代码和 pipeline。例外只有 interface.json 的两处（连接码 patch、给资源加 skill bundle，见 maayuan.md），都要用户同意。

## 做事顺序
1. **查沉淀**：`$M notes <关键词>`，有跑通的配方直接照做。
2. **找现成任务**：`$M tasks <关键词>`，没命中换两三个近义词（「登录」→「启动」）。找到后 `-v` 看选项，`$M run "<任务名>" --opt 选项=值 [--repeat N]`。没传的选项用默认值；「队伍1/2/3」是关卡页标签从左到右的顺序，不是队伍名。
   - 登录：`$M run "🚀 启动游戏" --opt 请选择游戏版本=<区服>`，同区服多个号加 `--opt 使用指定账号登录=Yes --opt 账号前3位=<xxx>`。「大号/小号」对应哪个号查 `$M notes 登录`，查不到问用户并记下。
3. **有相似任务**（有 7-15，要 8-5）：`$M run "<相似任务>" --opt … --dry` 看选项改了哪些节点，照着用 `--set 节点.字段=值` 改（可多次，`next` 多个用逗号分隔）。改得多就存成 JSON 文件传 `--override <文件>`；别在命令行里写 JSON，PowerShell 会吃掉双引号。
4. **都没有才自己探路**：`$M ocr` 看屏幕，`$M tap` 点，每步用 ocr 确认，不要连续盲点。坐标来源越靠前越准：① 文字 → `tap 文字`；② 图标、艺术字 → `crop` 成模板后 `tap 模板.png`；③ 读截图上的黄色网格，标注就是设备坐标，不用换算。
5. **路走通后写成 pipeline**，不要一直一下一下点。先读 [maayuan.md](references/maayuan.md) 和 [pipeline.md](references/pipeline.md)，尽量复用现成节点，用 `$M run <入口节点> --pipeline x.json` 跑。跑通后问用户要不要存到 `~/.maa-skill/bundle/pipeline/`（`$M reload` 后可直接 `$M run <入口>`）。

**战斗和抄作业**（洞窟、白鹄、地宫、活动高难关，或用户给了操作表）：先读 [copilot.md](references/copilot.md)，按它的顺序做。即使现成任务带「游戏内置自动战斗」，也先找作业，打输了白费次数。

**界面或机制不会操作**：先按 [guides.md](references/guides.md) 搜攻略，搜不到再问用户。

**打输了**（团灭、劝退、伤害不够都算，V3 自动重开也算，作业里写的检测重开除外）：先按 copilot.md 第 6 节诊断再重开，不擅自改表。

## 盯任务
- `run` 最多阻塞 540 秒，长任务加 `--bg`，然后后台运行 `$M watch --stall 45`，被叫醒后看摘要、处理、再挂。别用 `wait` 等长任务，卡住要很久才发现。
- 出现「⚠ 疑似卡死」或长时间「正在等待」：`stop`，再看画面。
- 出问题先看 `$M log`：走过的节点、在等什么、agent 报错（通常就是根因）、出错时的截图路径（比事后截图准）。不够再 grep `~/.maa-skill/` 下的 `agent.log`、`daemon.log`、`log/maa.log`。
- `入口未识别到` = 不在任务的起始界面：ocr 看看在哪，或先跑「🚀 启动游戏」。

## 收尾必记
不管成败，做完一件事就沉淀，并告诉用户记了什么、记在哪。写之前读 [note-taking.md](references/note-taking.md)。

| 学到的东西 | 放哪 |
|---|---|
| 只对这个账号/用户/机器成立 | `$M note <账号\|配方\|坑\|偏好> "【账号】一句话"`，限时内容加 `--until <日期>` |
| MaaYuan 节点有 bug | `bundle/pipeline/fix-<功能>.json`，并在 [bundle/README.md](bundle/README.md) 补一行 |
| 只在本机反复用的流程 | `~/.maa-skill/bundle/pipeline/<用途>.json`，notes 里记入口名 |
| 对所有玩家成立的知识 | 本 skill 的 references/ 或 scripts/；限时活动写 `references/events/` |

## 其他参考文档
| 文件 | 什么时候读 |
|---|---|
| [copilot-debug.md](references/copilot-debug.md) | 作业卡住、打不过、编队失败 |
| [manual-battle.md](references/manual-battle.md) | 控血、切目标、逐行动手打 |
| [xingshi.md](references/xingshi.md) | 装星石、看星石 |
| [rhythm.md](references/rhythm.md) | 音游活动：`scripts/rhythm.py` 自动打建鼓、阮（只支持 MuMu） |
| [game.md](references/game.md) | 资源、职业、战斗机制、密探演练、肉鸽、洞窟、白鹄 |
| [events.md](references/events.md) | 打限时活动前：先看索引，再读那个活动自己的文件 |
| [operators.md](references/operators.md) | 不要直接读，用 `$C ops <密探名…或作业id/回合表>` 摘要 |
| [maayuan.md](references/maayuan.md) | 除写 pipeline 外：港服战斗中断网、YuanHub 连接码和接口（用户在用才看） |

## 命令补充（`-h` 里没有的）
- `tap`：文字命中多个时最短的优先，所以 `tap 确定` 点的是按钮，不是含「确定」的正文；`--index n` 选第几个。
- `swipe`：原地滑动就是长按，如 `swipe 85 440 85 440 --ms 1500`。
- `shot --scale 0.4 -o <临时目录>/s.jpg` 看全屏，`--roi x,y,w,h` 放大局部，`--grid 0` 不画网格。
- `crop 名字 x,y,w,h` 后要 `$M reload`，pipeline 里写 `"template": "名字.png"`。
- `nodes 正则` / `node 名字` / `customs` 查 pipeline；`node --raw` 看不含 fix 的 MaaYuan 原版。
- 查 MaaYuan 怎么实现某功能：grep `<MaaYuan>/resource/base/pipeline/`，不要整个文件读。
