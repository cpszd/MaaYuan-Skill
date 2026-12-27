# Pipeline 速查（MaaFramework v5）

完整协议：https://github.com/MaaXYZ/MaaFramework/blob/main/docs/zh_cn/3.1-任务流水线协议.md

一个 json 文件就是 `{节点名: 节点定义}`。执行流程：从入口节点开始，识别命中就执行它的 action，然后在 `next` 列表里按顺序找第一个能识别命中的节点，跳过去继续。`next` 为空时任务成功结束。超过 `timeout` 都没有命中，就进入 `on_error`；`on_error` 也没有时任务失败。

```json
{
  "找关卡": {
    "recognition": "OCR", "expected": "挑战", "roi": [100, 900, 520, 200],
    "action": "Click",
    "next": ["确认出战", "[JumpBack]关闭弹窗"],
    "timeout": 15000, "post_delay": 1000
  },
  "确认出战": {"recognition": "TemplateMatch", "template": "start_btn.png", "threshold": 0.8, "action": "Click", "next": ["战斗结束"]},
  "关闭弹窗": {"recognition": "OCR", "expected": "^(确定|关闭)$", "action": "Click"},
  "战斗结束": {"recognition": "OCR", "expected": "胜利|失败", "action": "Click", "timeout": 300000}
}
```

## 常用字段
- `recognition`：可选 `DirectHit`（默认，直接命中）、`OCR`（参数 `expected` 为正则或正则列表，可加 `only_rec`）、`TemplateMatch`（`template` 为图片名或列表，`threshold` 默认 0.7）、`ColorMatch`（`lower`/`upper` 填 [B,G,R]，`count`）、`And`/`Or`、`Custom`（`custom_recognition` 和 `custom_recognition_param`）。
- 公共参数：`roi` 为 [x,y,w,h]，也可以填一个节点名，表示使用那个节点上次识别到的框；`roi_offset`；`inverse: true` 表示识别结果取反；`index` 取第几个结果；`order_by`。
- `action`：可选 `DoNothing`（默认）、`Click`（`target` 填 true、节点名或 [x,y,w,h]，`target_offset`）、`LongPress`、`Swipe`（`begin`、`end`、`duration`）、`ClickKey`（`key`）、`InputText`（`input_text`）、`StartApp`/`StopApp`（`package`）、`StopTask`、`Custom`（`custom_action` 和 `custom_action_param`）。
- 流程控制：`next`、`on_error`、`timeout`（毫秒，默认 20000）、`max_hit`（最多命中次数，可用来计数）、`pre_delay`/`post_delay`（默认 200）、`rate_limit`、`enabled`。
- `next` 里写 `[JumpBack]节点`：命中后执行该节点，然后回到当前节点继续识别，适合处理随机弹窗。写 `[Anchor]` 表示锚点。
- 字段也可以写成 v2 形式：`"recognition": {"type": "OCR", "param": {...}}`。`node` 命令输出的就是这种形式，两种可以混用。

## 技巧
- 复用项目已有节点：在自己的 `next` 里直接写项目节点名，或者用 `--set 项目节点.next=我的节点` 把项目流程接到自己的节点上。
- 不想执行项目里的某个节点时，用 override 设 `"enabled": false`。
- 计数循环：给某个节点设 `max_hit: N`，打满 N 次后它不再命中，流程会走向 `next` 里的下一个分支。
- 先在一个小 roi 里用 `ocr --roi` 验证 expected 能命中，再写进 pipeline。
- 点击位置尽量来自识别框：`target: true` 点本节点识别到的框，`target: "节点名"` 点另一个节点识别到的框；`[x,y,w,h]` 写死是最后手段，弹窗把按钮顶开、列表滚动时就点歪了。OCR 读不出的艺术字/图标，`crop` 成模板用 TemplateMatch。
