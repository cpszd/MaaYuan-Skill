# MaaYuan 参考

官方开发手册：https://maayuan.top/Developer/ 。手册和本文都可能过时，以 `$M nodes` / `$M node` 查到的为准。

## 约定
- 资源：简中在 `resource/base/`，繁中在 `resource/zh_tw/`，pipeline 按功能分在子目录 daily/dispatch/copilot/sp/... 里。
- 通用导航节点在 `mainmap.json`，弹窗在 `popups.json` / `interruptpop.json`。
- 图片路径相对于 `image/` 目录，比如 `"mainmap/xinzhi.png"`、`"common_reward.png"`。
- 结束任务时在 next 里写 `"stop"`，它是 MaaYuan 自带的 StopTask 节点。

## 可直接复用的节点（写进自己的 next 里）
- **导航**：`进入界面-XX` 会自动从任意位置导航过去，内部已处理弹窗和返回。XX 可以是：主线故事、历练、据点、观星、招募、密探、鸢报、心纸君、相见、恋念、名册、兰台、商城、活动、背包、地宫、秘宝、心纸营建、温泉山庄。
  对应的 `已在界面-XX` 用来检测是否已经在该界面。
- **返回**：`返回主界面`（左上角 home 按钮）、`返回主界面左半屏`/`右半屏`、`返回上级界面`。
- **弹窗**：`退出各类popups` 是总兜底，适合写成 `[JumpBack]退出各类popups`。单项弹窗有：`退出popup`（回复体力窗）、`new今日不再提醒popup`、`退出关卡扫荡popup`、`通用-关闭获得奖励`。
- **体力**：`new气力值回复` 会自动判断，需要白金币就中止，不需要就确认。
- **战斗**：`通用-战斗中`（OCR「回合」，next 已含胜利/失败/开自动；**5 分钟没打完会关游戏**，长战斗用 `--set 通用-战斗中.timeout=1200000` 或别用它）、`通用-OCR战斗胜利`、`通用-TM战斗胜利`、`通用-战斗失败`、`通用-点击所选战斗队伍`、`通用-点击开始扫荡`。

典型的新关卡骨架：
```json
{
  "打X关": {"next": ["X关-已在关卡页", "[JumpBack]进入界面-主线故事"]},
  "X关-已在关卡页": {"recognition": "OCR", "expected": "X-5", "roi": [17,256,690,991], "action": "Click", "next": ["X关-进入", "[JumpBack]退出各类popups"]},
  "X关-进入": {"recognition": "OCR", "expected": "进入关卡", "action": "Click", "next": ["[JumpBack]new气力值回复", "通用-战斗中"]}
}
```
入口节点没写 recognition 就是 DirectHit。

## Custom 动作（`"action": "Custom", "custom_action": 名字, "custom_action_param": {...}`）
- `SubTask`：`{"sub": ["节点1","节点2"], "continue": false, "strict": true}`，按顺序执行子任务。
- `NodeOverride`：`{"节点": {"字段": 值}}`，运行时修改节点。
- `DisableNode`：`{"node_name": "节点"}`。
- `ResetCount`：`{"nodes": ["节点"], "strict": false}`，重置 max_hit 计数。
- `AutoFormation`：按 copilot 方案自动编队，参数复杂，需要时看 `agent/custom/action/autoformation.py`。
- `EnergyCheck`：检测体力并决定下一步。

## Custom 识别（`"recognition": "Custom", "custom_recognition": 名字, "custom_recognition_param": {...}`）
- `CompareNum`：`{"roi": [x,y,w,h], "expected": 550, "operator": ">="}`，OCR 数字比大小，适合判断体力或货币够不够。
- `PureNum`：`{"roi": [x,y,w,h], "expected": "12"}`，预处理后再 OCR 数字。
- `ColorOCR` / `ColorOCRWithFallback`：`{"target_color": [R,G,B], "tolerance": 55, "recognition": "某OCR节点"}`，按颜色过滤后再 OCR。
- `OCRWithSimilarity`：`{"expected": "名字", "threshold": 0.55}`，模糊匹配，适合识别容易认错的人名。
- `TemplateMatchThreshold`：`{"threshold_x100": 80, "template_match_param": {"template": "x.png"}}`。
- 其余的用 `$M customs` 列出，参数看 `<项目>/agent/custom/` 里对应类的 docstring（用 grep 找，别整个文件读）。

## 坑
- 数字 OCR 建议 `"model": "en", "only_rec": true`，并加上 `"replace": [["O","0"],["o","0"]]`。
- 要兼容繁中时，OCR expected 尽量用简繁同形的字，或写成正则 `"开始|開始"`。
- 弹窗用 `[JumpBack]` 处理，不用手册里的 `interrupt`。
- 「气力值回复」那一串节点不要放进 JumpBack，用 `new气力值回复`。
- 已修的 MaaYuan 节点问题见 [bundle/README.md](../bundle/README.md)。表里的现象又出现，说明官方改了节点、fix 没盖上：用 `$M node <节点>` 和 `--raw` 对照。
- 想让 MaaYuan 界面自己跑的任务也用上 fix：先问用户，备份后在 interface.json 每个资源的 `path` 末尾加 skill 的 `bundle` 目录（绝对路径，简中、繁中分开加）。MaaYuan 更新会覆盖，更新后先 `node --raw` 看官方修没修，没修再问用户要不要重加。
- 刚 `connect` 时分辨率可能是 (0,0)，第一次识别会全部失败；`status` 显示 720x1280 后再跑。
- 自动选择战斗队伍：`maa.py` 跑抄作业V3 时用 `选队伍-换N`（`team_nodes`）。MaaYuan 界面和其他任务用官方的 `通用-检测所选战斗队伍`，它在标签偏高的关卡页会一直点，在编队编辑页会死循环并点乱队伍。
- OCR `expected` 是正则**搜索**：`"确定"` 会命中弹窗正文「是否确定替换」。按钮写 `"^确定$"` 或用 roi 框住。
- `自动编队-命盘检测-失败` 在 roi `262,616,215,148` 里 OCR 到「石」字就 `stop`（提示「请手动调整命盘」），没开命盘检查也会。先截图看是什么：真是命盘问题就调；是误报就临时 `--set 自动编队-命盘检测-失败.enabled=false`。
- 港服战斗中弹断网/「网络信号弱」（「重试」「重登」）：先重开加速（`$M run 启动biubiu加速`），切回游戏（`$M shell "monkey -p com.qookkagames.codekite.gw.hk -c android.intent.category.LAUNCHER 1"`，不会重启；其他区服包名 grep `StartApp`）点「重试」，一般能保住战斗进度；不行再点「重登」。
- 用户可以把 `~/.maa-skill/log/maa.log` 上传到 https://maaloganalyzer.maafw.com/ 分析。

## YuanHub 连接码（可选，一个实例切多个号）
用户不用 YuanHub 就跳过这两节：据点任务的「同步到YuanHub」、采集密探信息的「同步至YuanHub」选 No 时只存本地，不需要连接码。只有百宝箱的「星石背包整理」必须有码。

- `python <skill目录>/scripts/hub_token.py patch`：让每个任务各填一份连接码。不 patch 的话一个实例只有一份，切号跑的几个号会全传进同一个 YuanHub 账号。**MaaYuan 更新后要重跑**，任务里填好的码在 config.json，不受影响。
- `hub_token.py show`：列出每个实例每段是哪个号（如 `港服123`；不切号的段沿用同服上一段）。
- `hub_token.py set`：读 `~/.maa-skill/hub_tokens.json`（`{"官服": "码", "港服123": "码"}`，键名用 show 看到的），给已勾选的据点日常/派遣四合一/据点情报二合一打开同步并填码。patch 和 set 都要先关掉 MaaYuan。码不要写进 skill。`hub_token.py box` 见下面的开放接口。
- skill 自己跑这些任务（`maa.py`）时，用 `--opt token=<码>` 传连接码。

## YuanHub 开放接口（可选）
地址 `https://api.yuanhug.cn`，请求头 `Authorization: Bearer <连接码>`；码绑定一个游戏号；缺权限返回 403，让用户去网站上勾选。文档 https://yuanhug.cn/developers 。练度上传走另一个地址，见下。
- `GET /open-api/operator/account`（任意有效码）：这个码绑的是哪个号、哪个服。上传前先看一眼，免得传错号。
- `GET /open-api/operator/current`（`operator:read`）：这个号的全部练度，`data[].entries` 以密探 id 为键；`level`、`elite`、`star_level`、`disc_loadouts`、`combat_stats` 的编码和百宝箱采集文件一致，名字用 `<MaaYuan>/agent/operators.json` 的 id 对。用户说练度传过 YuanHub 时不用重新扫：`python <skill目录>/scripts/hub_token.py box <账号>` 拉下来并登记成 box（第一次写 `<账号>=<hub_tokens.json 的键>`，不给名字就更新全部登记过的）。
- `GET /open-api/calendar/events`（`calendar:read`）：这个号所属游戏的全部活动和起止日期。**直接跑 `python <skill目录>/scripts/hub_token.py calendar`**，列出没结束的活动和起止时间，不用自己读连接码；码在 `hub_tokens.json` 里用「日历」开头的键名（如 `日历-如鸢`）。
- 上传练度：用 `<MaaYuan>/agent/custom/action/operator_growth_exchange.py` 的 `preview_v3_document` 看改动，再 `commit_v3_document`（参数是采集文件、`https://api-hub.maayuan.com`、码；要用 MaaYuan 自带的 python）。提交是直接覆盖，先查预览里有没有人被改低、用户在网站上手写的命盘名有没有被冲掉。import 这个模块会在当前目录生成 `debug/`，别在 git 仓库里跑。
