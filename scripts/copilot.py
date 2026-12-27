"""MaaYuan 作业工具：从作业站 share.maayuan.top 搜索/下载作业，或把回合表编译成作业 pipeline。

生成的 json 交给 `maa.py run "✨ 自动抄作业V3" --pipeline <文件>` 运行。只用标准库。
"""
import argparse
import contextlib
import difflib
import json
from collections import Counter
import os
import re
import shutil
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://share.maayuan.top/api"
OUT_DIR = Path(os.environ.get("MAA_SKILL_HOME", Path.home() / ".maa-skill")) / "copilot"

# 坐标与延时取自作业站最近生成的作业（720x1280），按号位 1~5，每个号位略有不同，照抄不统一
ATTACK_TARGET = {1: [56, 1060, 5, 5], 2: [180, 1060, 5, 5], 3: [357, 1060, 5, 5], 4: [496, 1060, 5, 5], 5: [646, 1060, 5, 5]}
UP_SWIPE = {1: ([77, 1060, 10, 1], [77, 670, 10, 1]), 2: ([220, 1060, 1, 1], [225, 668, 1, 1]), 3: ([357, 1060, 1, 1], [357, 714, 1, 1]),
            4: ([496, 1060, 1, 1], [496, 679, 1, 1]), 5: ([646, 1060, 1, 1], [642, 700, 1, 1])}
DOWN_SWIPE = {1: ([73, 1060, 1, 1], [73, 1258, 1, 1]), 2: ([221, 1060, 1, 1], [221, 1251, 1, 1]), 3: ([357, 1060, 1, 1], [357, 1237, 1, 1]),
              4: ([496, 1060, 1, 1], [496, 1258, 1, 1]), 5: ([646, 1060, 1, 1], [646, 1258, 1, 1])}
# 全灭/左上角重开后、以及开了「胜利后继续」时重新进关卡的节点；--stage 给这几个词时用，否则按关卡名 OCR
REENTRY = {
    "洞窟左": {"抄作业进入关卡-洞窟": {"recognition": "OCR", "expected": ["前", "往"], "replace": ["煎", "前"], "roi": [237, 810, 82, 89],
                                    "action": "Click", "target": [258, 833, 42, 39], "pre_delay": 1500, "next": ["抄作业准备开始战斗"], "timeout": 20000}},
    "洞窟右": {"抄作业进入关卡-洞窟": {"recognition": "OCR", "expected": ["前", "往"], "replace": ["煎", "前"], "roi": [558, 804, 79, 89],
                                    "action": "Click", "target": [581, 832, 41, 41], "pre_delay": 1500, "next": ["抄作业准备开始战斗"], "timeout": 20000}},
    "白鹄": {"抄作业进入关卡-白鹄": None},  # MaaYuan 自带
}
SP_TARGET = {1: [76, 1114, 17, 18], 2: [214, 1116, 23, 13], 3: [355, 1118, 17, 10], 4: [498, 1115, 13, 16], 5: [634, 1118, 16, 11]}
TARGET_SWITCH = {"R": ([603, 413, 18, 21], "切换至右侧目标"), "L": ([154, 648, 1, 1], "切换至左侧目标")}
DELAY = {"A": 3000, "U": 5000, "D": 3000, "S": 3000}
STAR_CHECK = {  # 回合开始时检测星（无则重开）
    "橙星": {"upper": [255, 255, 120], "lower": [180, 160, 40]},
    "紫星": {"upper": [198, 115, 227], "lower": [112, 54, 133]},
    "蓝星": {"upper": [79, 142, 189], "lower": [59, 122, 169]},
}
# 与作业站一致（text_doc：DownRestart=阵亡检测、RetreatRestart=退场检测）；agent 里两者实现相同，都查阵亡/退场/放逐
RESTART_ACTION = {"阵亡": "DownRestart", "退场": "RetreatRestart", "复制": "BirdRestart", "龙气": "DragonRestart"}
EXTRA_RE = re.compile(r"(R|L|AUTO|重开|吕布|W\d+|I\d+,\d+|(?:阵亡|退场|复制|龙气)[1-5])@(\d+)")
SYMBOLS = {"↑": "U", "U": "U", "A": "A", "↓": "D", "D": "D", "S": "S", "圈": "S"}
NAMES = {"U": "大招", "A": "普攻", "D": "防御", "S": "SP"}
ARROWS = {"U": "↑", "A": "A", "D": "↓", "S": "S"}


def api(path, **query):
    url = f"{API}{path}" + ("?" + urllib.parse.urlencode(query) if query else "")
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "maayuan-skill"}), timeout=30) as r:
        res = json.loads(r.read())
    if res.get("status_code") != 200:
        sys.exit(f"作业站返回错误: {res}")
    return res["data"]


def turn_count(actions):
    return len({m.group(1) for k in actions for m in [re.match(r"回合(\d+)行动", k)] if m})


def load_box(account):
    import maa
    box = maa.box_load(account)
    if box is None:
        sys.exit(f"{account} 没有登记 box 文件（maa.py box list 看登记情况）")
    return box


def box_check(opers, box):
    """作业阵容对照 box -> [(名字, 问题列表, 满足命盘的方案名)]；问题空 = 这人没问题。"""
    import maa
    ops, out = None, []
    for o in opers:
        n = o.get("name")
        if not n or n == "-" or o.get("unrestricted"):
            continue
        e = box.get(n)
        if not e:
            out.append((n, ["没有"], None))
            continue
        bad = []
        have, need = maa.box_stars(e), o.get("star_level") or 0
        if have is not None and have < need:
            bad.append(f"{maa.box_star_text(e)}<{need}星")
        if (e.get("level") or 100) < 90:
            bad.append(f"{e['level']}级")
        want = [v for v in o.get("discs_selected") or [] if v > 0]
        fit = None
        if want:
            ops = operators() if ops is None else ops
            discs = ops.get(n, {}).get("discs", [])
            want = [discs[v - 1] for v in want if v <= len(discs)]
            miss = {k: [d["abbreviation"] for d in want if d["ot_name"] not in got] for k, got in maa.box_discs(e)}
            fit = next((k for k, m in miss.items() if not m), None)
            if not fit and miss:
                k = min(miss, key=lambda k: len(miss[k]))
                bad.append(f"命盘缺{','.join(miss[k])}（{k}最接近）")
        out.append((n, bad, fit))
    return out


def box_brief(rows):
    bad = [f"{n}{'/'.join(b)}" if b != ["没有"] else f"缺{n}" for n, b, _ in rows if b]
    return "✓" if not bad else " ".join(bad)


def cmd_search(args):
    data = api("/copilot/query", document=args.keyword, page=1, limit=args.limit, order_by=args.order)
    box = load_box(args.box) if args.box else None
    for it in data["data"]:
        c = json.loads(it["content"])
        opers = " ".join(f"{o['name']}{o.get('star_level', '')}" for o in c.get("opers", []))
        # 标题常不写层数/关卡，作业实际针对的关卡看 level_recognition_name（如地宫 "55"、"遗迹1"）
        lv = c.get("level_recognition_name") or c.get("level_meta", {}).get("cat_three", "")
        print(f"{it['id']} | {it['name']}/{it['cat_one']}/{lv} | {c['doc']['title'][:40]} | {opers} | "
              f"{turn_count(c.get('actions', {}))}回合 | {it['views']}看 {it['upload_time'][:10]}"
              + (f" | box: {box_brief(box_check(c.get('opers', []), box))}" if box else ""))
    if not data["data"]:
        print("（无结果）")


def cmd_box(args):
    """逐人对照：作业/攻略表要的星级、命盘，box 里有没有。"""
    import maa
    box = load_box(args.account)
    for src in args.src:
        rows = box_check(load_opers(src), box)
        print(f"== {src}: {box_brief(rows)}")
        for n, bad, fit in rows:
            e = box.get(n)
            info = f"{e.get('level', '?')}级 {maa.box_star_text(e)} 攻{e.get('combat_stats', {}).get('observed_attack', '?')}" if e else ""
            print(f"  {n}  {info}  {'；'.join(bad) or '✓'}" + (f"  命盘用{fit}" if fit else ""))


def cmd_get(args):
    it = api(f"/copilot/get/{args.id}")
    c = json.loads(it["content"])
    out = Path(args.out or OUT_DIR / f"{args.id}.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(c["actions"], ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"已保存 {out}")
    print(f"{it['name']} | {c['doc']['title']} | {turn_count(c['actions'])}回合")
    print("阵容:", " ".join(f"{o['name']}{o.get('star_level', '')}星" for o in c.get("opers", [])))
    if c["doc"].get("details"):
        print("说明:", c["doc"]["details"].replace("\n", " ")[:600])


def resource_root():
    """当前选用的 MaaYuan 资源目录（如 <MaaYuan>/resource/base），取自 maa.py setup 写的 config.json。"""
    cfg = json.loads((OUT_DIR.parent / "config.json").read_text(encoding="utf-8"))
    proj = Path(cfg["project"])
    res = json.loads((proj / "interface.json").read_text(encoding="utf-8")).get("resource", [])
    sel = next((r for r in res if r["name"] == cfg.get("resource")), res[0])
    # 用户可能把 skill 的 bundle 也挂进了 interface.json，取 MaaYuan 目录里的最后一个
    paths = [(proj / p.replace("{PROJECT_DIR}", str(proj))).resolve() for p in sel["path"]]
    return next((p for p in reversed(paths) if p.is_relative_to(proj.resolve())), paths[-1])


def operators():
    """MaaYuan 的 agent/operators.json：名字 -> 密探（discs 命盘列表、prof/subProf 等）。"""
    f = resource_root().parent.parent / "agent" / "operators.json"
    return {o["name"]: o for o in json.loads(f.read_text(encoding="utf-8"))["OPERATORS"]} if f.exists() else {}


# 表头「# 命盘/主星/辅星: 格1 格2 …」-> opers 字段，格式同作业站
HEADER_FIELDS = {"命盘": "discs_selected", "主星": "disc_star_stones", "辅星": "disc_assist_stars"}
STAR_NAMES = {
    "主星": set("天府 天相 巨门 太阳 廉贞 太阴 紫微 七杀 天机 武曲 破军 天同 天梁 贪狼".split()),
    "辅星": set("红鸾 阴煞 天魁 八座 陀螺 地劫 解神 禄存 文曲 天钺 火星 文昌 天巫 左辅 铃星 恩光 三台 擎羊 天贵 天姚 天马 天刑 右弼 地空".split()),
}


def disc_index(op, name):
    """命盘简称/全名（或直接写序号）-> discs_selected 的值：operators.json 里 discs 的序号，从 1 开始；前缀 ! = 禁用（负数）。"""
    neg, name = name.startswith("!"), name.lstrip("!")
    if name.isdigit():
        return -int(name) if neg else int(name)
    for i, d in enumerate(op.get("discs", []), 1):
        if name in (d.get("abbreviation"), d.get("ot_name")):
            return -i if neg else i
    raise ValueError(f"{op['name']} 没有命盘 {name!r}，可选: {' '.join(d['abbreviation'] for d in op.get('discs', []))}")


def header_opers(text):
    """表头 -> opers。「# 号位: A B C D E」是阵容；「# 命盘/主星/辅星:」按号位一格、空格分隔，格内逗号分隔，- = 不限。"""
    rows = {k: v.split() for k, v in re.findall(r"^\s*#\s*(号位|命盘|主星|辅星)\s*[:：]\s*(.+)", text, re.M)}
    opers = [{"name": n} for n in rows.get("号位", [])]
    if any(a == "-" != b for a, b in zip(rows.get("号位", []), rows.get("号位", [])[1:])):
        raise ValueError("「# 号位」中间有空位：队员总是靠左排，空位只会在最后，多半是抄漏了人或抄错了列")
    ops = None
    for key, field in HEADER_FIELDS.items():
        if key not in rows:
            continue
        if len(rows[key]) != len(opers):
            raise ValueError(f"「# {key}」应有 {len(opers)} 格（和「# 号位」一一对应），实际 {len(rows[key])}")
        for o, cell in zip(opers, rows[key]):
            vals = [] if cell in ("-", "—", "任意") else [v for v in re.split(r"[,，]", cell) if v]
            if key == "命盘":
                if not vals:  # 不限，或空号位（号位写 -）
                    o[field] = [0, 0, 0]
                    continue
                ops = operators() if ops is None else ops
                if o["name"] not in ops:
                    raise ValueError(f"operators.json 里没有密探 {o['name']!r}，命盘没法换算")
                o[field] = [disc_index(ops[o["name"]], v) for v in vals] + [0] * (3 - len(vals))
            else:
                vals = [re.sub(r"\d+级?$", "", v) for v in vals]  # 攻略面板写「武曲60」「武曲60级」= 星石名+等级
                bad = [v for v in vals if v not in STAR_NAMES[key] and v != "任意" and "属性" not in v]
                if bad:
                    raise ValueError(f"{o['name']} 的{key}不认识: {' '.join(bad)}（写星石名，或「阳属性增伤」这类词条）")
                o[field] = vals + [""] * (3 - len(vals))
    return opers


def header_lines(opers):
    """opers -> 表头行，header_opers 的逆过程。"""
    lines = [f"# 号位: {' '.join(o['name'] for o in opers)}"]
    ops = None
    for key, field in HEADER_FIELDS.items():
        cells = []
        for o in opers:
            vals = [v for v in o.get(field) or [] if v not in (0, "", "任意")]
            if key == "命盘" and vals:
                ops = operators() if ops is None else ops
                discs = ops.get(o["name"], {}).get("discs", [])
                vals = [("!" if v < 0 else "") + (discs[abs(v) - 1]["abbreviation"] if abs(v) <= len(discs) else str(abs(v))) for v in vals]
            cells.append(",".join(map(str, vals)) or "-")
        if any(c != "-" for c in cells):
            lines.append(f"# {key}: " + " ".join(cells))
    return lines


def install_copilot(name, c):
    """actions 写进 <资源>/pipeline/copilot/<name>，完整内容（含 opers 阵容）写进 resource/copilot-cache/<name>（自动编队读阵容用）。"""
    root = resource_root()
    pipe_dir, cache_dir = root / "pipeline" / "copilot", root.parent / "copilot-cache"
    # 自动编队按属性/职业筛选，要字符串；operators.json 里是 list，原样留给它会 TypeError 后卡在选队伍
    ops = operators()
    for o in c.get("opers", []):
        for k in ("prof", "subProf"):
            v = o.get(k) or ops.get(o["name"], {}).get(k)
            if v:
                o[k] = v[0] if isinstance(v, list) else v
    pipe_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)
    # 自动编队要求目录里只有一份作业；cache 里留着旧作业的话，命盘检查会按旧作业的阵容去切命盘
    for old in [*pipe_dir.glob("*.json"), *cache_dir.glob("*.json")]:
        if old.name != "copilot_config.json":
            old.unlink()
            print(f"移除旧作业 {old.parent.name}/{old.name}")
    (pipe_dir / name).write_text(json.dumps(c["actions"], ensure_ascii=False, indent=1), encoding="utf-8")
    (cache_dir / name).write_text(json.dumps(c, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"已导入 {pipe_dir / name}")


def add_delay(actions, delay):
    """点击被动画吞掉（没出手的卡还亮着）时，给每个行动和回合开始都多等一会。"""
    if not delay:
        return
    for k, node in actions.items():
        if re.fullmatch(r"回合\d+行动\d+|检测回合\d+", k):
            node["post_delay"] = node.get("post_delay", 0) + delay
    print(f"每个行动/回合开始后的延迟 +{delay}ms")


def cmd_install(args):
    """等同 GUI 里用神秘代码导入作业。"""
    it = api(f"/copilot/get/{args.id}")
    c = json.loads(it["content"])
    add_delay(c["actions"], args.delay)
    install_copilot(f"{args.id}.json", c)
    print(f"{it['name']} | {c['doc']['title']} | {turn_count(c['actions'])}回合")
    print("阵容:", " ".join(f"{o['name']}{o.get('star_level', '')}星" for o in c.get("opers", [])))
    if c["doc"].get("details"):
        print("说明:", c["doc"]["details"].replace("\n", " ")[:600])
    print("下一步: maa.py reload，再在编队界面 run \"✨ 自动抄作业V3\" --opt 启用自动编队=Yes")


def parse_cell(cell, slot):
    """'4↑5A' -> [(4, slot, 'U'), (5, slot, 'A')]"""
    if cell in ("-", "—", ""):
        return []
    parts = re.findall(r"(\d+)([^\d]+)", cell)
    if not parts or "".join(n + s for n, s in parts) != cell:
        raise ValueError(f"看不懂的格子: {cell!r}")
    out = []
    for n, syms in parts:
        for i, sym in enumerate(syms):  # 5↑↑ = 第 5 个出手连续放两次大
            if sym not in SYMBOLS:
                raise ValueError(f"看不懂的动作 {sym!r}（格子 {cell!r}），可用 ↑/U A ↓/D S")
            out.append((int(n), slot, SYMBOLS[sym], i))
    return out


def extra_node(tok):
    """附加动作 -> 节点（不含 next）。"""
    if tok[0] == "W":
        return {"post_delay": int(tok[1:]), "focus": f"等待{tok[1:]}ms"}
    if tok in TARGET_SWITCH:
        target, label = TARGET_SWITCH[tok]
        return {"action": "Click", "target": target, "post_delay": 2000, "duration": 800, "focus": label}
    if tok == "AUTO":
        return {"recognition": "OCR", "expected": "手", "roi": [635, 610, 85, 95], "action": "Click",
                "timeout": 60000, "focus": "开始自动战斗"}
    if tok == "重开":
        return {"focus": "左上角重开"}
    if tok == "吕布":
        return {"recognition": "TemplateMatch", "template": ["copilot/lb_l2h.png", "copilot/lb_h2l.png"], "roi": [15, 1072, 690, 95],
                "action": "Click", "pre_delay": 500, "post_delay": 3000, "focus": "点击吕布-切换形态"}
    if tok[0] == "I":
        x, y = map(int, tok[1:].split(","))
        return {"action": "Click", "target": [x, y, 1, 1], "pre_delay": 500, "post_delay": 1500, "focus": "关卡内互动"}
    kind, pos = tok[:2], int(tok[2])
    return {"action": "Custom", "custom_action": RESTART_ACTION[kind], "custom_action_param": {"position": pos},
            "focus": f"{pos}号位{kind}检测重开"}


def parse_table(table_text):
    """表格每行: `回合: 1号位 2号位 3号位 4号位 5号位 [| 附加动作...]` -> [(回合, seq, star)]。"""
    turns = []
    for raw in table_text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        m = re.match(r"(\d+)\s*[:：]\s*(.*)$", line)
        if not m:
            raise ValueError(f"行格式错误: {raw!r}")
        cells_part, _, extra = m.group(2).partition("|")
        cells = cells_part.split()
        if len(cells) != 5:
            raise ValueError(f"第{m.group(1)}回合应有 5 格，实际 {len(cells)}: {raw!r}")
        steps = [s for i, c in enumerate(cells, 1) for s in parse_cell(c, i)]
        orders = sorted({s[0] for s in steps})
        if orders != list(range(1, len(orders) + 1)) or len({(s[0], s[3]) for s in steps}) != len(steps):
            raise ValueError(f"第{m.group(1)}回合出手顺序不连续: {orders}")
        pre, star = {}, None
        for tok in extra.split():
            if tok in STAR_CHECK:
                star = tok
                continue
            em = EXTRA_RE.fullmatch(tok)
            if not em:
                raise ValueError(f"看不懂的附加动作 {tok!r}")
            pre.setdefault(int(em.group(2)), []).append(em.group(1))
        seq = []
        # 按（序号, 第几段）排：同一序号的多段（1↑↑↑↓）保持书写顺序，不能按动作字母排
        steps.sort(key=lambda s: (s[0], s[3]))
        for order, slot, kind, rep in steps + [(len(orders) + 1, None, None, 0)]:  # 序号=最后+1 表示放在回合末尾
            if rep == 0:
                seq += [("X", tok) for tok in pre.pop(order, [])]
            if slot:
                seq.append((slot, kind))
        if pre:
            raise ValueError(f"第{m.group(1)}回合附加动作的序号不存在: {sorted(pre)}")
        turns.append((int(m.group(1)), seq, star))
    autos = [(t, i) for t, (_, seq, _) in enumerate(turns) for i, s in enumerate(seq) if s == ("X", "AUTO")]
    if autos and autos[0] != (len(turns) - 1, len(turns[-1][1]) - 1):
        raise ValueError("AUTO（开启自动战斗）只能是整份作业的最后一个动作")
    return turns


def build(table_text, stage=None):
    """把回合表编译成作业 pipeline 节点。附加动作见 references/copilot.md"""
    turns = parse_table(table_text)

    nodes = {}
    for ti, (turn, seq, star) in enumerate(turns):
        nxt_turn = f"检测回合{turns[ti + 1][0]}" if ti + 1 < len(turns) else None
        first = f"回合{turn}行动1"
        if star:
            nodes[f"第{turn}回合{star}检测"] = {"recognition": "ColorMatch", **STAR_CHECK[star], "roi": [58, 160, 103, 88],
                                           "count": 50, "focus": f"第{turn}回合有{star}", "next": [first]}  # 没星时由检测回合的 on_error 重开
            first = f"第{turn}回合{star}检测"
        nodes[f"检测回合{turn}"] = {
            "recognition": {"type": "Custom", "param": {"custom_recognition": "ColorOCR", "custom_recognition_param": {
                "target_color": [118, 175, 122], "recognition": f"战斗回合{turn}识别"}}},
            "focus": f"当前：第{turn}回合", "next": [first],
            "on_error": ["抄作业点左上角重开"], "timeout": 3000, "post_delay": 4000}
        nodes[f"战斗回合{turn}识别"] = {"recognition": {"type": "OCR", "param": {
            "model": "en", "only_rec": True, "roi": [641, 50, 43, 27], "expected": str(turn)}}}
        for i, (a, b) in enumerate(seq, 1):
            last = i == len(seq)
            name = f"回合{turn}行动{i}"
            nxt = ["抄作业战斗胜利-check"] + ([nxt_turn] if last and nxt_turn else [] if last else [f"回合{turn}行动{i + 1}"])
            if a == "X":
                node = extra_node(b)
                if node.get("action") == "Custom":
                    node["custom_action_param"]["node"] = name
                if b == "重开":
                    nxt = ["抄作业点左上角重开"]
            else:
                if b == "A":
                    node = {"action": "Click", "target": ATTACK_TARGET[a]}
                elif b == "S":
                    node = {"action": "Click", "target": SP_TARGET[a], "pre_delay": 500}
                else:
                    begin, end = (UP_SWIPE if b == "U" else DOWN_SWIPE)[a]
                    node = {"action": "Swipe", "begin": begin, "end": end, "duration": 800}
                node.update(post_delay=DELAY[b], focus=f"行动:{a}号位{NAMES[b]}")
            node["next"] = nxt
            if last and not nxt_turn:
                node["timeout"] = 60000
            nodes[name] = node
    if stage in REENTRY:
        (entry, node), = REENTRY[stage].items()
        if node:
            nodes[entry] = node
    elif stage:
        entry = "抄作业找到关卡-OCR"
        nodes[entry] = {"recognition": "OCR", "expected": stage, "roi": [0, 297, 720, 1030], "action": "Click",
                        "target_offset": [0, 0, 0, 0], "pre_delay": 2000, "timeout": 20000, "next": ["抄作业进入关卡"]}
    else:
        entry = "抄作业暂停提醒"
    nodes["抄作业点左上角重开"] = {
        "recognition": "TemplateMatch", "template": "back.png", "green_mask": True, "threshold": 0.5, "roi": [6, 8, 123, 112],
        "action": "Click", "pre_delay": 500, "post_delay": 2000, "timeout": 20000, "focus": "正在尝试点左上角重开",
        "next": ["[JumpBack]抄作业确定左上角重开", "[JumpBack]抄作业退出兰台木桩", entry]}
    # V3 开了「胜利后继续」时，抄作业结束 -> 这个节点（MaaYuan 不自带，作业站作业都带）
    nodes["抄作业胜利后继续"] = {"focus": "战斗胜利，尝试继续", "next": [entry]}
    return nodes


def cmd_build(args):
    text = Path(args.table).read_text(encoding="utf-8")
    nodes = build(text, args.stage)
    add_delay(nodes, args.delay)
    opers = header_opers(text)
    if args.install:  # 表头就是阵容和命盘/星石要求，装进 MaaYuan 后可用自动编队、命盘检查，xingshi.py job 也能读
        if not opers:
            sys.exit("--install 需要表头写「# 号位: 名字1 名字2 …」")
        opers = [o for o in opers if o["name"] != "-"]  # 自动编队会真的去找叫「-」的密探，找不到就停
        doc = {"title": Path(args.table).stem, "details": ""}
        install_copilot(Path(args.table).stem + ".json", {"doc": doc, "opers": opers, "actions": nodes})
        print("\n".join(header_lines(opers)))
        print("下一步: maa.py reload，在编队界面选好队伍标签，run \"✨ 自动抄作业V3\" --opt 启用自动编队=Yes（不用 --pipeline）"
              + ("；表头写了命盘就加 --opt 启用命盘检查=Yes" if any(o.get("discs_selected") for o in opers) else "")
              + (f"；星石：xingshi.py job {Path(args.table).stem}" if any(o.get("disc_star_stones") or o.get("disc_assist_stars") for o in opers) else ""))
    else:
        out = Path(args.out or OUT_DIR / (Path(args.table).stem + ".json"))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(nodes, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"已生成 {out}")
    print(f"{sum(1 for k in nodes if k.startswith('检测回合'))} 个回合，{sum(1 for k in nodes if '行动' in k)} 个动作")
    if args.show:
        for k, v in nodes.items():
            if k.startswith("检测回合"):
                t = k[4:]
                print(f"回合{t}: " + " / ".join(nodes[x]["focus"].replace("行动:", "") for x in nodes if x.startswith(f"回合{t}行动")))


def node_token(v):
    """行动节点 -> (号位, 动作) 或 ("X", 附加动作)；认 build 和作业站两种写法（作业站部分节点只有 text_doc）。"""
    f, td = v.get("focus", ""), v.get("text_doc", "")
    m = re.match(r"行动:(\d)号位(大招|普攻|防御|SP)", f)
    if m:
        return int(m.group(1)), {n: k for k, n in NAMES.items()}[m.group(2)]
    if f.startswith("等待"):
        return "X", "W" + (re.search(r"\d+", f) or [str(v.get("post_delay", 0))])[0]
    for tok, (_, label) in TARGET_SWITCH.items():
        if f == label:
            return "X", tok
    if f == "开始自动战斗":
        return "X", "AUTO"
    if "吕布" in f:
        return "X", "吕布"
    kind = {a: k for k, a in RESTART_ACTION.items()}.get(v.get("custom_action"))
    if kind:
        return "X", f"{kind}{v['custom_action_param']['position']}"
    if "关卡内互动" in (f, td):
        x, y, w, h = v["target"]
        return "X", f"I{x + w // 2},{y + h // 2}"
    if f == "左上角重开" or v.get("next") == ["抄作业点左上角重开"]:
        return "X", "重开"
    return "X", "?" + re.sub(r"\s+", "_", td or f or "未知节点")


def job_turns(actions):
    """作业 actions -> [(回合, [token...], 星检测)]"""
    turns = []
    for t in sorted(int(k[4:]) for k in actions if re.fullmatch(r"检测回合\d+", k)):
        idx = sorted(int(m.group(1)) for k in actions for m in [re.fullmatch(rf"回合{t}行动(\d+)", k)] if m)
        star = next((s for s in STAR_CHECK if f"第{t}回合{s}检测" in actions), None)
        seq = [node_token(actions[f"回合{t}行动{i}"]) for i in idx]
        if ("X", "AUTO") in seq:  # 开自动后 next 直接到胜利判定，作业站作业里 AUTO 之后的节点执行不到
            turns.append((t, seq[:seq.index(("X", "AUTO")) + 1], star))
            break
        turns.append((t, seq, star))
    return turns


def load_full(src):
    """本地 json 路径 / 已装进 MaaYuan 的作业名（build --install 的表格文件名）/ 作业站 id -> 作业内容"""
    if Path(src).exists():
        return json.loads(Path(src).read_text(encoding="utf-8"))
    if not src.isdigit():
        cached = resource_root().parent / "copilot-cache" / f"{src}.json"
        if cached.exists():
            return json.loads(cached.read_text(encoding="utf-8"))
        raise RuntimeError(f"找不到 {src}：没有这个文件，也不是已装的作业名")
    return json.loads(api(f"/copilot/get/{src}")["content"])


def load_opers(src):
    """回合表 / 作业 json / 已装作业名 / 作业站 id -> opers"""
    p = Path(src)
    if p.is_file() and p.suffix.lower() != ".json":
        return header_opers(p.read_text(encoding="utf-8"))
    return load_full(src).get("opers", [])


def load_job(src):
    """-> (actions, opers)；本地 json 可以是完整作业，也可以只有 actions"""
    d = load_full(src)
    return d.get("actions", d), d.get("opers", [])


def to_table(turns):
    lines = []
    for t, seq, star in turns:
        cells, extras, order = [[] for _ in range(5)], [], 0
        for a, b in seq:
            if a == "X":
                extras.append(f"{b}@{order + 1}")
            else:
                order += 1
                cells[a - 1].append(f"{order}{ARROWS[b]}")
        tail = extras + ([star] if star else [])
        lines.append(f"{t}: " + " ".join("".join(c) or "-" for c in cells) + (" | " + " ".join(tail) if tail else ""))
    return lines


def cmd_table(args):
    actions, opers = load_job(args.src)
    text = "\n".join((header_lines(opers) if opers else []) + to_table(job_turns(actions))) + "\n"
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"已保存 {args.out}")
    print(text, end="")
    if re.search(r"\?\S*@", text):
        print("注意：带 ? 的是表格语法写不出的节点，build 会报错，要手动处理")


def tok_str(tok):
    return tok[1] if tok[0] == "X" else f"{tok[0]}{ARROWS[tok[1]]}"


def cmd_diff(args):
    """自己的回合表 vs 参考作业：逐回合比动作序列。默认忽略等待（延迟属于实现细节），--wait 也比。"""
    text = Path(args.table).read_text(encoding="utf-8")
    mine = {t: (seq, star) for t, seq, star in job_turns(build(text))}
    ref_actions, ref_opers = load_job(args.ref)
    ref_names = [o["name"] for o in ref_opers]
    ref = {t: (seq, star) for t, seq, star in job_turns(ref_actions)}
    my_names = [o["name"] for o in header_opers(text)]
    if ref_names and my_names != ref_names:
        print(f"阵容不同: 我 {' '.join(my_names) or '（未写）'} | 参考 {' '.join(ref_names)}")
    keep = (lambda tok: True) if args.wait else (lambda tok: not (tok[0] == "X" and tok[1].startswith("W")))
    bad = 0
    for t in sorted(mine.keys() | ref.keys()):
        a = [tok_str(x) for x in mine.get(t, ([], None))[0] if keep(x)]
        b = [tok_str(x) for x in ref.get(t, ([], None))[0] if keep(x)]
        sa, sb = mine.get(t, (None, None))[1], ref.get(t, (None, None))[1]
        if a == b and sa == sb:
            continue
        bad += 1
        ma, mb = [], []
        for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            wrap = (lambda xs: xs) if op == "equal" else (lambda xs: [f"[{x}]" for x in xs])
            ma += wrap(a[i1:i2])
            mb += wrap(b[j1:j2])
        print(f"回合{t}:" + (f"  星检测 我={sa} 参考={sb}" if sa != sb else ""))
        print("  我  : " + (" ".join(ma) if t in mine else "（没有这回合）"))
        print("  参考: " + (" ".join(mb) if t in ref else "（没有这回合）"))
    print(f"共 {len(mine.keys() | ref.keys())} 回合，{bad} 回合不同" + ("" if args.wait else "（已忽略等待）"))


OPS_DOC = Path(__file__).resolve().parent.parent / "references" / "operators.md"


def roster(srcs):
    """密探名、作业 id、回合表、作业 json、已装作业名混着给 -> 名单（按号位，去掉空位）。"""
    cache, names = resource_root().parent / "copilot-cache", []
    for a in srcs:
        if a.isdigit() or Path(a).is_file() or (cache / f"{a}.json").exists():
            names += [o["name"] for o in load_opers(a)]
        else:
            names.append(a)
    return [n for n in dict.fromkeys(names) if n and n != "-"]


def cmd_ops(args):
    """operators.md 只摘和阵容有关的部分：开头说明 + 通用规则里不针对别的密探的条目 + 这几人各自的小节，省得整篇读进来。"""
    names = roster(args.names)
    if not names:
        sys.exit("没有阵容：给密探名，或作业 id / 回合表 .txt / 作业 json")
    keys = names + (["双蛇"] if {"酆公玖", "酆公珠"} & set(names) else [])
    intro, *sections = re.split(r"(?m)^(?=## )", OPS_DOC.read_text(encoding="utf-8"))
    known = set(operators()) | {"双蛇"}  # 读不到 operators.json 时通用规则全留
    out, found = [intro.split("\n", 1)[1].strip()], set()
    for sec in sections:
        head, _, body = sec.partition("\n")
        if head.strip() == "## 通用规则":
            keep = []
            for line in body.splitlines():
                lead = line.split("：", 1)[0]
                if line.startswith("  - ") and not any(k in lead for k in keys) and any(n in lead for n in known):
                    continue  # 多动来源里讲别的密探的条目
                keep.append(line)
            out.append(head + "（只留和阵容有关的条目）\n" + "\n".join(keep).strip())
        elif any(k in head for k in keys):
            found |= {k for k in keys if k in head}
            out.append(sec.strip())
    print("\n\n".join(out))
    missing = [n for n in names if n not in found and not (n in ("酆公玖", "酆公珠") and "双蛇" in found)]
    if missing:
        print(f"\n没收录：{' '.join(missing)}（搜法见开头）")


def job_stage(actions):
    """作业的重进关卡方式 -> build 的 --stage；build 表达不了的返回 None。"""
    entry = actions.get("抄作业胜利后继续", {}).get("next", [""])[0]
    if entry == "抄作业进入关卡-洞窟":
        return "洞窟" + actions[entry].get("text_doc", "")
    if entry == "抄作业进入关卡-白鹄":
        return "白鹄"
    if entry == "抄作业找到关卡-OCR":
        return actions[entry].get("expected")


def cmd_selfcheck(args):
    """拉作业站最新作业，table -> build 往返后逐节点比对，查本脚本的坐标/延时/节点写法是否还和作业站生成器一致。
    作者手调的单个动作延迟不算差异，只看每种动作最常见的延迟是否等于 DELAY。"""
    jobs = []
    for page in range(1, (args.n + 99) // 100 + 1):
        jobs += api("/copilot/query", page=page, limit=min(100, args.n - len(jobs)), order_by="id", desc="true")["data"]
    diffs, delays, skipped, same = Counter(), {k: Counter() for k in NAMES}, Counter(), 0
    for it in jobs:
        actions = json.loads(it["content"]).get("actions", {})
        stage = job_stage(actions)
        if not stage:
            skipped["重进关卡方式 build 不支持"] += 1
            continue
        if any(isinstance(v, dict) and set(v.get("next") or []) & {"抄作业全灭重开", "抄作业点左上角重开"}
               for k, v in actions.items() if k.startswith("回合")):
            skipped["动作后接全灭/左上角重开（表格写不出）"] += 1
            continue
        turns = job_turns(actions)
        if any(tok[0] == "X" and tok[1].startswith("?") for _, seq, _ in turns for tok in seq):
            skipped["有表格写不出的节点"] += 1
            continue
        if any(v.get("focus") == "开始自动战斗" and len(v.get("next", [])) > 1 for v in actions.values() if isinstance(v, dict)):
            skipped["开自动后还有回合"] += 1
            continue
        bad = False
        for name, node in build("\n".join(to_table(turns)), stage).items():
            ref = actions.get(name)
            if ref is None:
                diffs[(re.sub(r"\d+", "N", name), "缺节点", "", "")] += 1
                bad = True
                continue
            tok = node_token(node) if re.fullmatch(r"回合\d+行动\d+", name) else None
            if tok and tok[0] != "X":
                delays[tok[1]][ref.get("post_delay")] += 1
            for f in (node.keys() | ref.keys()) - {"focus", "text_doc"} - ({"post_delay"} if tok and tok[0] != "X" else set()):
                a, b = (json.dumps(x.get(f), ensure_ascii=False, sort_keys=True) for x in (node, ref))
                if a != b:
                    diffs[(re.sub(r"\d+", "N", name), f, a[:60], b[:60])] += 1
                    bad = True
        same += not bad
    checked = len(jobs) - sum(skipped.values())
    print(f"最新 {len(jobs)} 份作业（{jobs[-1]['upload_time'][:10]} ~ {jobs[0]['upload_time'][:10]}），比对 {checked} 份，{same} 份逐节点一致")
    for why, n in skipped.most_common():
        print(f"  跳过 {n} 份：{why}")
    for kind, cnt in delays.items():
        if cnt:
            top = cnt.most_common(1)[0][0]
            print(f"{NAMES[kind]}延迟：作业站最常见 {top}，本脚本 {DELAY[kind]}" + ("" if top == DELAY[kind] else "  ← 不一致"))
    if diffs:
        print("差异（节点 | 字段 | 本脚本 | 作业站 | 次数）：")
        for (name, f, a, b), n in diffs.most_common(args.top):
            print(f"  {name} | {f} | {a} | {b} | {n}")


# ---------------------------------------------------------------- 手动编队（关卡页/编队页，通过 maa.py 的 daemon 操作设备）
# 不清空队伍：家具历险的历险密探不能下阵，V3 自动编队会卡住；只想补人、换队长时也不用整队重编

EDIT_SLOT_X = [85, 215, 345, 475, 605]  # 编队页号位卡片 x，y=440；按住直接拖到别的号位 = 两人对调，拖到空位无效
EDIT_STAR_ROI = [[x - 55, 575, 115, 25] for x in EDIT_SLOT_X]  # 卡片底部的星条，用来看这格有没有人；等级数字压在白头发上时 OCR 读不出（令狐茂）
EDIT_EMPTY = 125  # 星条平均灰度：有人 92~103，空位 150~151
LONG_PRESS_MS = 1200  # 编队页原地长按号位卡片 = 跳到该密探详情页
# 筛选面板的属性/职业按钮、备选列表一排 5 列名字的框，取自 MaaYuan agent 的 AutoFormation
ATTR_FILTER = {"地": [141, 393, 17, 11], "水": [284, 393, 14, 13], "火": [424, 389, 17, 14], "风": [568, 389, 20, 18],
               "阳": [142, 462, 13, 11], "阴": [284, 467, 13, 9], "混沌": [425, 466, 20, 11]}
SUBPROF_FILTER = {"pojun": [143, 605, 12, 11], "longdun": [281, 607, 14, 9], "qihuang": [430, 606, 13, 9],
                  "shenji": [579, 606, 10, 10], "guidao": [145, 682, 19, 12]}
PICK_COLS = [[27, 1013, 136, 61], [166, 1013, 123, 52], [295, 1012, 124, 52], [426, 1012, 126, 55], [557, 1012, 121, 55]]


def device():
    import maa
    import xingshi
    if xingshi.CFG is None:
        xingshi.CFG = maa.load_cfg()
        if "运行中" in xingshi.call("status"):
            raise RuntimeError("有任务在跑，先等它结束")
    return xingshi


def run_node(X, node, override=None):
    out = X.call("run", task=node, override=override or {})
    if "成功" not in out:
        raise RuntimeError(f"{node} 没跑通: {out}")


def to_stage(X):
    """回到关卡页（有「开始战斗」的出战页），返回 (按号位排的名字，空位不返回, 1 号位卡片坐标)。
    有的出战页卡片下不显示名字（如家具历险爱拼才会赢），就从「队长」标签点进编队页长按逐个读，读完退回关卡页。"""
    blank = 0
    for _ in range(8):
        pg, items = X.wait_page(["关卡"], timeout=4)
        if pg == "关卡":
            team = X.stage_team(items)
            if team:
                return [t.text for t in team], (team[0].x, team[0].y - 140)
            leader = next((t for t in items if t.text == "队长"), None)
            blank += 1
            if leader and blank >= 3:  # 连读几次都没名字，不是动画没播完，是这个布局不显示名字
                card = (leader.x + 33, leader.y + 120)  # 「队长」竖排在 1 号位卡片左上角
                tab = X.current_tab()
                names = edit_team(X, card)
                if X.page()[0] == "编队":
                    X.back(2.0)
                if X.wait_page(["关卡"])[0] != "关卡":
                    raise RuntimeError("从编队页没退回关卡页")
                X.restore_tab(tab)
                return names, card
            time.sleep(1)  # 刚退回来时卡片还在动画里，读不到名字
            continue
        if pg != "编队":
            raise RuntimeError("先停在关卡页（有「开始战斗」）或编队页")
        X.back(2.0)
    raise RuntimeError("回不到关卡页，或关卡页上读不到队伍")


def edit_team(X, card):
    """关卡页 -> 编队页：数出几个人（队员靠左排），长按 1 号位跳到密探详情页，
    读左上竖排的名字，点右侧箭头切到下一个（按号位走完队员后会接着走密探列表，所以只读 n 个）。
    最后按返回（直接回到关卡页）。名字单独框住读，全屏 OCR 常把「吕布」读成「昌布」。"""
    ops, names = operators(), []
    to_edit(X, card)
    n = count_members(X)
    if not n:
        return []
    X.swipe(EDIT_SLOT_X[0], 440, EDIT_SLOT_X[0], 440, ms=LONG_PRESS_MS, wait=2.0)
    if X.page()[0] == "编队":
        raise RuntimeError("长按 1 号位没跳到密探详情页")
    for _ in range(n):
        for _ in range(4):
            texts = [t.text for t in X.ocr([0, 250, 250, 400])]
            # 先找完全一致的：same 允许 3 字名错一个字，「诸葛亮」会先匹配上名单里的「诸葛瑾」
            found = [s for s in texts if s in ops] or [n for s in texts for n in ops if X.same(s, n)]
            if found:
                break
            time.sleep(0.5)
        else:
            raise RuntimeError(f"{len(names) + 1} 号位的详情页没读到名字")
        names.append(found[0])
        if len(names) < n:
            X.click(690, 640, 1.5)  # 下一个
    X.back(2.0)
    return names


def count_members(X, want=None, timeout=6):
    """编队页有几个人。上阵、撤下有动画，连着两次一样才算；给了 want 就等到变成它为止。"""
    end, last = time.time() + timeout, None
    while True:
        n = sum(int(v.split(",")[0]) < EDIT_EMPTY for v in X.call("bright", rois=EDIT_STAR_ROI).split())
        if n == last and want in (None, n) or time.time() > end:
            return n
        last = n
        time.sleep(0.4)


def to_edit(X, card):
    X.click(*card, 2.0)  # 点 1 号位卡片
    if X.wait_page(["编队"])[0] != "编队":
        raise RuntimeError("没进编队页")
    if any("长按密探可以查看" in t.text for t in X.ocr()):
        skip_guide(X, card)


def skip_guide(X, card):
    """没进过演练的号第一次进编队页有新手引导遮罩，挡住筛选和拖动：照引导长按 1 号位 → 点详情页左上的名字框
    → 点「命盘」，再返回两次回到关卡页，重新进编队页。"""
    X.swipe(EDIT_SLOT_X[0], 440, EDIT_SLOT_X[0], 440, ms=LONG_PRESS_MS, wait=3.0)
    X.click(69, 420, 1.5)
    if any("点击命盘" in t.text for t in X.ocr()):
        X.click(611, 1040, 3.0)
    for _ in range(3):
        if X.page()[0] == "关卡":
            break
        X.back(2.0)
    X.click(*card, 2.0)
    if X.wait_page(["编队"])[0] != "编队" or any("长按密探可以查看" in t.text for t in X.ocr()):
        raise RuntimeError("新手引导没关掉，截图看一下")


def show_team(names):
    return " ".join(f"{i}.{n}" for i, n in enumerate(names, 1)) or "（空）"


def filter_override(op):
    def act(table, keys):
        roi = table.get(keys[0]) if keys and len(keys) == 1 else None
        return {"type": "Click", "param": {"target": roi}} if roi else {"type": "DoNothing", "param": {}}
    return {"自动编队-筛选-属性": {"action": act(ATTR_FILTER, op.get("prof"))},
            "自动编队-筛选-职业": {"action": act(SUBPROF_FILTER, op.get("subProf"))}}


def pick_one(X, name, op):
    """编队页：按属性/职业筛选后逐行找 name，点上阵。找不到返回 False。"""
    run_node(X, "自动编队-打开筛选面板", filter_override(op))
    last = None
    for _ in range(40):
        row = []
        for roi in PICK_COLS:
            row += [t for t in X.ocr(roi) if re.fullmatch(r"[一-鿿]{2,4}(\+\d+)?", t.text)]
        for t in row:
            if not X.same(re.sub(r"\+\d+$", "", t.text), name):
                continue
            if any("上阵" in s.text for s in X.ocr([t.x - 65, t.y - 110, 130, 50])):
                return True  # 已在队里，再点就撤下了
            X.click(t.x, t.y - 50, 1.5)  # 点头像，名字条会点到上一行
            if not any("上阵" in s.text for s in X.ocr([t.x - 65, t.y - 110, 130, 50])):
                raise RuntimeError(f"点了 {name} 没上阵（队伍满了？）")
            return True
        if [t.text for t in row] == last:  # 翻到底了
            return False
        last = [t.text for t in row]
        run_node(X, "上滑-密探编队-一行")
    return False


def cmd_team(args):
    if args.set and args.tab is None:
        sys.exit("--set 要同时给 --tab N（换哪支队伍）；关卡页没有队伍标签时给 --tab 0")
    X = device()
    if args.tab and X.page()[0] == "编队":  # 编队编辑页的标签认不出来，先退回关卡页
        to_stage(X)
    if args.tab:
        import maa
        run_node(X, "选队伍", maa.team_nodes(args.tab))
    if args.set:
        return set_team(X, args.set)
    print("队伍:", show_team(to_stage(X)[0]))


def add_members(X, names):
    """编队页：逐个补人，返回没找到的。补完清掉筛选，备选列表恢复全部。"""
    ops = operators()
    missing = [n for n in names if not pick_one(X, n, ops.get(n, {}))]
    run_node(X, "自动编队-打开筛选面板", filter_override({}))
    return missing


def drop_member(X, slot):
    """编队页：点 slot（从 0 数）的卡撤下，后面的人往左补。"""
    n = count_members(X)
    X.click(EDIT_SLOT_X[slot], 450, 1.2)
    if count_members(X, want=n - 1) != n - 1:
        raise RuntimeError(f"{slot + 1} 号位没撤下来（必须上阵的密探？），截图看看")


def set_team(X, names):
    """整队换成 names：撤掉不要的，补上缺的，再排号位。最后一个人撤不掉，所以一个都不留时先留 1 号位的旧人，补满 4 个新人再撤。"""
    if len(set(names)) != len(names) or len(names) > 5:
        sys.exit("--set 要 1~5 个不重复的密探名")
    team, card = to_stage(X)
    print("当前:", show_team(team))
    keep = [t for t in team if any(X.same(n, t) for n in names)]
    todo = [n for n in names if not any(X.same(n, t) for t in keep)]
    drop = [i for i, t in enumerate(team) if t not in keep]
    missing = []
    if todo or drop:
        to_edit(X, card)
        last = None if keep or not drop else drop.pop(0)
        for i in reversed(drop):  # 从右往左撤，左边的位置不变
            drop_member(X, i)
        if last is None:
            missing = add_members(X, todo)
        else:
            missing = add_members(X, todo[:4])
            if len(missing) < len(todo[:4]):  # 一个新人都没上就别撤，队伍不能空
                drop_member(X, last)
                missing += add_members(X, todo[4:]) if todo[4:] else []
    if missing:
        print("现在:", show_team(to_stage(X)[0]))
        sys.exit(f"✗ 没找到: {' '.join(missing)}")
    order_team(X, names)


def cmd_pick(args):
    X = device()
    team, card = to_stage(X)
    todo = [n for n in args.names if not any(X.same(n, t) for t in team)]
    print("当前:", show_team(team))
    if len(team) + len(todo) > 5:
        sys.exit(f"补 {' '.join(todo)} 后超过 5 人，先撤人")
    if not todo:
        print("都已在队里")
        return
    to_edit(X, card)
    missing = add_members(X, todo)
    print("现在:", show_team(to_stage(X)[0]))
    if missing:
        sys.exit(f"✗ 没找到: {' '.join(missing)}")


def cmd_order(args):
    order_team(device(), args.names)


def order_team(X, names):
    team, card = to_stage(X)
    print("当前:", show_team(team))
    cur, moves = list(team), []
    for i, name in enumerate(names):
        j = next((k for k, n in enumerate(cur) if X.same(name, n)), None)
        if j is None:
            sys.exit(f"{name} 不在队里，先 pick")
        if j != i:
            moves.append((j, i))
            cur[i], cur[j] = cur[j], cur[i]
    if not moves:
        print("顺序已经对了")
        return
    to_edit(X, card)
    for j, i in moves:
        X.swipe(EDIT_SLOT_X[j], 440, EDIT_SLOT_X[i], 440, ms=500)
    team = to_stage(X)[0]
    print("现在:", show_team(team))
    if len(team) != len(cur) or not all(X.same(a, b) for a, b in zip(team, cur)):  # 和前面一样容 OCR 错 1 字
        sys.exit(f"✗ 和目标不一致，目标: {' '.join(cur)}")


# ---------------------------------------------------------------- 逐行动手打（战斗页，表里有「A 到不能 A」「留 N 个小怪」这类看场上情况的格子时）

CARD_ROI = [[x - 60, 1150, 120, 40] for x in (73, 220, 357, 496, 646)]  # 卡牌底部金色火焰装饰，各密探都一样；头像区受立绘深浅影响分不开
CARD_LIT = 100  # 平均灰度高于它算亮（还能出手）：实测亮 109~162（阿蝉亮着只有 109~119），出手后变暗 57~92
CARD_DEAD_SAT = 20  # 平均饱和度低于它算阵亡（卡变灰白）：阵亡 5~8，活着的多在 60 以上，蛾使闪光时会掉到 38
TARGET_ROI = [200, 175, 300, 50]  # 顶部血条：当前目标的名字
TARGET_HP_ROI = [240, 200, 290, 24]  # 血条上的「当前/最大」：和名字一起框时 7 位数常整段漏检（boss 1000000/1000000）
TARGET_HP_ROI2 = [230, 190, 320, 40]
ROUND_ROI = [480, 40, 240, 50]
WAIT = {"A": 3.5, "U": 5.5, "D": 3.5, "S": 3.5}
ACT_RE = re.compile(r"([1-5])([AUDS])(\+?)$|([RLN]|AUTO)$|W(\d+(?:\.\d+)?)$|I(\d+),(\d+)$")


def center(r):
    return r[0] + r[2] // 2, r[1] + r[3] // 2


def read_round(X):
    for roi in (ROUND_ROI, [150, 30, 550, 200]):  # 狂风天气第 11 回合月亮刚好挡在窄框里，宽框回退可正常读出
        m = re.search(r"回合\s*(\d+)", "".join(t.text for t in X.ocr(roi)))  # 「回合 3/20」，演练没有上限只显示「回合3」
        if m:
            return int(m.group(1))
    return None


def read_target(X):
    items = X.ocr(TARGET_ROI)
    name = next((t.text for t in items if re.fullmatch(r"[一-鿿]+", t.text)), "?")
    # 各框各有短处：和名字一起框 7 位数常整段漏检，只框血量那行又常把「/」读成 7（1417700/1417700 → 14177007141770），
    # 偶尔只读出半截（100000/1）。依次试，哪个读出完整的「当前/最大」就用哪个
    for roi in (None, TARGET_HP_ROI, TARGET_HP_ROI2):
        m = re.search(r"(\d+)\s*/\s*(\d+)", " ".join(t.text for t in (X.ocr(roi) if roi else items)))
        if m and len(m.group(2)) >= len(m.group(1)):
            return name, (int(m.group(1)), int(m.group(2)))
    return name, None


def fmt_target(t):
    name, hp = t
    return f"{name} {hp[0]}/{hp[1]}" if hp else f"{name} ?"


def read_cards(X):
    """每张卡 (灰度, 饱和度)。"""
    return [tuple(map(int, v.split(","))) for v in X.call("bright", rois=CARD_ROI).split()]


def card_state(v):
    return "亡" if v[1] < CARD_DEAD_SAT else "亮" if v[0] > CARD_LIT else "暗"


def is_lit(v):
    return card_state(v) == "亮"


def card_states(X, vals):
    """阵亡看饱和度；退场/放逐的卡上有字，同 MaaYuan 的 RetreatCheck 一样 OCR「退」「放」（一次 OCR 整排，按 x 归到号位）。"""
    states = [card_state(v) for v in vals]
    for t in X.ocr([0, 800, 720, 400]):
        if re.search(r"退场|放逐", t.text):
            states[min(range(5), key=lambda i: abs(CARD_ROI[i][0] + 60 - t.x))] = "退"
    return states


def show_cards(X, vals, states=None):
    states = states or card_states(X, vals)
    return "卡牌 " + " ".join(f"{i}{st}" for i, st in enumerate(states, 1)) + f"（灰度 {' '.join(str(v[0]) for v in vals)}）"


SCENE_ROI = [[x, 250, 90, 500] for x in range(0, 720, 90)]  # 敌人区竖条，各条平均灰度当画面指纹
SCENE_STILL = 3  # 指纹各条变化都不超过它 = 画面没动（待机呼吸、粒子特效只差 0~2）


def scene(X):
    return [int(v.split(",")[0]) for v in X.call("bright", rois=SCENE_ROI).split()]


def scene_diff(a, b):
    return max(abs(p - q) for p, q in zip(a, b))


def moved(a, b):
    return scene_diff(a, b) > SCENE_STILL


def settle(X, timeout=8):
    """等击杀/切目标/大招动画播完：敌人区画面和卡牌亮暗连续两次（隔 1 秒）都不变才算停。
    刚打死敌人时敌人圈还在转，这时点 R/L 不生效，读卡牌会把还能动的读成暗、过场黑屏读成亡。"""
    end, last = time.time() + timeout, None
    while time.time() < end:
        cur = (scene(X), [card_state(v) for v in read_cards(X)])
        if last and not moved(last[0], cur[0]) and last[1] == cur[1]:
            return
        last = cur
        time.sleep(1)


def switch(X, d, wait=1.5):
    """切目标后核对画面转了没有，没转（动画中点击被吞）就等动画停了再点一次。只有一个敌人时两次都不会转，返回 False。
    点之前先等画面停稳：上一个人的攻击动画还在播时画面本来就在动，点击被吞也会被当成转了（圣不由己 T3 张飞打完接 R）。"""
    settle(X, timeout=6)
    for _ in range(2):
        before = scene(X)
        X.click(*center(TARGET_SWITCH[d][0]), wait)
        if moved(before, scene(X)):
            return True
        settle(X)
    return False


CARD_FACE_ROI = [[x - 60, 820, 120, 320] for x in (73, 220, 357, 496, 646)]  # 立绘区
CARD_REACT, FACE_REACT = 104, 0.7  # 出手成功时底部灰度先掉到 96~103、立绘暗到一半（120→60）；被吞的底部一直 >=109、立绘差 5 以内
# 不能看「亮度变了多少」：能量满的卡会闪光，不出手底部也在 109~139 之间晃


def do_move(X, slot, kind):
    """大招/下拉/圈一次。被吞（回合刚开始横幅还没消失时最常见）就等画面停稳再来一次。
    判吞：出手前后卡都亮着、期间卡牌一下都没暗过；大招和圈还要敌人区也没动。有一条不满足就当出手了，宁可漏一下也不多做一次。"""
    def look():
        return [int(v.split(",")[0]) for v in X.call("bright", rois=[CARD_ROI[slot - 1], CARD_FACE_ROI[slot - 1], *SCENE_ROI]).split()]

    def fire():
        """做一次，返回像不像被吞。"""
        lit, (_, face0, *s0) = is_lit(read_cards(X)[slot - 1]), look()
        if kind == "S":
            X.click(*center(SP_TARGET[slot]), 0)
        else:
            (b, e) = (UP_SWIPE if kind == "U" else DOWN_SWIPE)[slot]
            X.swipe(*center(b), *center(e), ms=800, wait=0)
        t0, reacted = time.time(), False
        while time.time() - t0 < WAIT[kind]:
            low, face, *s1 = look()
            reacted |= low <= CARD_REACT or face < face0 * FACE_REACT or kind != "D" and scene_diff(s0, s1) > IDLE_MAX
            time.sleep(0.03)
        return lit and not reacted and is_lit(read_cards(X)[slot - 1])

    if not is_lit(read_cards(X)[slot - 1]):
        settle(X, timeout=5)  # 横幅盖着时整屏压暗，亮着的卡也读成暗；停稳了还暗就是真动不了，照做一次不重试
    if fire():
        settle(X)
        print(f"    {slot}{kind} 没反应（点击被吞），再来一次")
        if fire():
            print(f"    ⚠ {slot}{kind} 还是没反应（能量不够、被控？），截图看看")


CARD_X = [73, 220, 357, 496, 646]
CARD_FACE_Y = 1000  # 卡牌中部：普攻点 y=1060 偶尔没反应（金乌枝3 张飞连续行动时连着两次），点这里能出手


ACT_PEEK = (0.5, 1.3)  # 点完普攻这段时间连看敌人区：实测出手动画在 0.5~1.4 秒指纹差 14~55，1.5 秒后回到 1~2；被吞的一直 0~2
IDLE_MAX = 9  # 待机也在晃的 boss（白鹄葛洪待机差到 8，真出手 10~62）按待机幅度比；待机差超过它的（扇翅膀的乌鸦）分不清，不补


def idle_sway(X, secs=2.5):
    """不点任何东西时敌人区自己晃多少：每条的最大减最小。只和一帧比的话，结果随那帧晃到哪而变（葛洪 4~8），摆幅稳定是 8。"""
    t0, frames = time.time(), []
    while time.time() - t0 < secs:
        frames.append(scene(X))
    return max(max(c) - min(c) for c in zip(*frames))


def attack(X, slot):
    """普攻一次。目标已死（0 血）先切到活着的；点了没出手就点卡牌中部再来一次。
    「没出手」要同时满足：点完敌人区画面一点没动、卡还亮、目标名字血量没变。只看后两条不够：打坚固/护盾/闪避时血量不变，
    这人还有下一次行动时卡也还亮，会多打一下。待机也会晃的 boss，后两条满足时再量一段待机幅度，点完的晃动没超过它才算没动；
    晃得太大的敌人（扇翅膀的乌鸦）分不清，就不补，宁可漏一下也不多打一下。"""
    before = read_target(X)
    if before[1] and before[1][0] == 0:
        settle(X)  # 死亡/复活动画里会读到 0 血（鲁肃没凑齐村民时被打死会回满血），停稳了还是 0 才切
        before = read_target(X)
        if before[1] and before[1][0] == 0:
            switch(X, "R")
            before = read_target(X)

    def tap(x, y):
        s0, t0 = scene(X), time.time()
        X.click(x, y, ACT_PEEK[0])
        peak = 0
        while time.time() - t0 < ACT_PEEK[1]:
            peak = max(peak, scene_diff(s0, scene(X)))
        time.sleep(max(0, WAIT["A"] - (time.time() - t0)))
        return peak

    def swallowed():
        if peak > IDLE_MAX or not (before[1] and is_lit(read_cards(X)[slot - 1]) and read_target(X) == before):
            return False
        return peak <= SCENE_STILL or peak <= idle_sway(X) <= IDLE_MAX

    peak = tap(*center(ATTACK_TARGET[slot]))
    if swallowed():
        settle(X)  # 出手动画还没播完时血量也还没变，等停稳再判断
        if swallowed():
            print(f"{slot}A 点了没出手，改点卡牌中部")
            peak = tap(CARD_X[slot - 1], CARD_FACE_Y)
            if swallowed():
                print(f"⚠ {slot}号位还是没出手（卡亮着、目标 {fmt_target(before)} 没变），截图看看")


def is_settled(X):
    """结算页底部按钮（胜/败是艺术字常读不出，确定/再次挑战/去提升稳）。"""
    return any(t.text in ("确定", "再次挑战", "去提升") for t in X.ocr([58, 1086, 623, 88]))


def battle_result(X):
    """结算页的胜/败。大字是艺术字，OCR 认不出，用 MaaYuan 的模板；文字上败了有「去提升」，胜了有「获得奖励」，但密探演练两样都没有。"""
    big = [385, 480, 260, 240]
    for _ in range(3):
        texts = [t.text for t in X.ocr()]
        if any("去提升" in t for t in texts) or "点" in X.call("find", template="yecheng/fail.png", roi=big):
            return "败"
        if any("获得奖励" in t for t in texts) or "点" in X.call("find", template="ym/victory.png", roi=big):
            return "胜"
        time.sleep(1)
    return "胜败没认出，截图看"


def read_stable_target(X, limit=10):
    """连续两次（隔 1 秒）读到一样的目标和血量才算数，返回 (目标, 稳不稳)：连击中途、死亡动画里的血量还会变。"""
    end, last = time.time() + limit, read_target(X)
    while time.time() < end:
        time.sleep(1)
        cur = read_target(X)
        if cur == last and cur[1]:
            return cur, True
        last = cur
    return last, False


def wait_ready(X, timeout=8):
    """新回合能出手了没有：回合数先变，「我方回合」横幅还盖着时画面是静止的、整屏压暗，这时出手会被吞。
    等画面停稳而且有卡亮起；全员被控时没卡会亮，等满 timeout 就算。"""
    end = time.time() + timeout
    time.sleep(1)
    while time.time() < end:
        settle(X, timeout=max(1, end - time.time()))
        if any(map(is_lit, read_cards(X))):
            return


class TurnWatch:
    """敌方回合每秒截一张图，同时 OCR 画面中间的台词/提示（机制提示常一闪而过）。只留最近 10 个回合的截图。"""
    ROI = [40, 225, 620, 560]
    KEEP = 10

    def __init__(self, X, r0):
        import maa
        root = maa.HOME / "shots" / "turns"
        self.X, self.t0, self.seen = X, time.time(), []
        self.dir = root / f"{time.strftime('%m%d-%H%M%S')}-R{r0}"
        self.dir.mkdir(parents=True, exist_ok=True)
        for old in sorted(p for p in root.iterdir() if p.is_dir())[:-self.KEEP]:
            shutil.rmtree(old, ignore_errors=True)

    def tick(self):
        name = f"{time.time() - self.t0:04.1f}s.jpg"
        self.X.call("shot", out=str(self.dir / name), scale=0.5, grid=0)
        for t in self.X.ocr(self.ROI):
            zh = "".join(re.findall(r"[一-鿿]", t.text))
            if len(zh) >= 4 and zh not in ("我方回合", "敌方回合") and not any(difflib.SequenceMatcher(None, zh, z).ratio() > 0.7 for z, *_ in self.seen):
                self.seen.append((zh, t.text, name))

    def report(self):
        for _, text, name in self.seen:
            print(f"    台词/提示「{text}」（{name}）")
        print(f"    敌方回合截图 {self.dir}")


def wait_next_round(X, r0, timeout=60):
    """等到下一回合（返回回合数）或结算（返回「结算」），期间盯敌方回合的台词。"""
    watch = TurnWatch(X, r0)
    try:
        return _wait_next_round(X, r0, timeout, watch)
    finally:
        watch.report()


def _wait_next_round(X, r0, timeout, watch):
    end, lit_n = time.time() + timeout, 0
    while time.time() < end:
        time.sleep(0.7)
        watch.tick()
        r = read_round(X)
        if r is not None and r0 is not None and r != r0:
            wait_ready(X)
            return r
        if is_settled(X):
            return "结算"
        # 还有人能动，回合不会自己推进。敌方回合里卡偶尔闪亮一下，连续 3 次都亮才算
        lit = [i + 1 for i, v in enumerate(read_cards(X)) if is_lit(v)]
        lit_n = lit_n + 1 if lit else 0
        if lit_n >= 3:
            return f"{'、'.join(map(str, lit))} 号位还亮着，回合没推进（漏了谁的行动？）"
    return None


PANEL_ARROW = (711, 653)  # 右侧面板收起时剩下的小箭头


def battle_mode(X):
    """右侧「手动/自动」按钮显示的当前模式和位置；没认到返回 (None, None)。"""
    for t in X.ocr([635, 610, 85, 95]):
        for key, mode in (("手", "手动"), ("自", "自动")):
            if key in t.text:
                return mode, (t.x, t.y)
    return None, None


def ensure_manual(X):
    """游戏会记住上一把的自动开关，出手前先切回手动，并确认按钮真的变成了「手动」。右侧面板收着时按钮不显示，先点小箭头展开。"""
    clicked = False
    for i in range(6):
        mode, pos = battle_mode(X)
        if mode == "手动":
            if clicked:
                print("    ⚠ 游戏开着自动战斗，已切回手动")
            return
        if mode == "自动":
            X.click(*pos, 1.5)
            clicked = True
        else:
            # 「详情」和它在同一块面板上，一起看不见就是面板收着
            opened = any("详情" in t.text for t in X.ocr([630, 480, 90, 200]))
            if opened and i > 1:
                return  # 面板开着、本来就没有这个按钮（密探演练的机制关），只能手动
            if not opened and i and not is_settled(X):
                X.click(*PANEL_ARROW)
            time.sleep(1)
    if clicked:
        raise RuntimeError("切不回手动（按钮一直是「自动」），截图看一下")
    # 认不到就不出手：游戏可能一直在自动打，照着表点只会添乱
    raise RuntimeError("已经在结算页，没有出手" if is_settled(X) else "没认到「手动/自动」按钮，没有出手，截图看一下")


START_ROI = [44, 936, 627, 329]  # 「开始战斗」按钮出现的范围


def cmd_start(args):
    """选好队伍标签、核对阵容，再点「开始战斗」，等到真的进了战斗。核对不过就不点。"""
    import maa
    X, want = device(), roster(args.team or [])
    if X.page()[0] == "编队":
        to_stage(X)
    if args.tab and X.page()[0] == "关卡" and not X.current_tab():
        raise RuntimeError("没开打：这个页面没有队伍标签，写 --tab 0")
    if args.tab:
        run_node(X, "选队伍", maa.team_nodes(args.tab))
    team = to_stage(X)[0]

    def fire():
        """点之前最后看一眼标签：读阵容时可能进过密探详情页，标签会跳。"""
        now = X.current_tab()
        if now != (args.tab or None):
            raise RuntimeError(f"没开打：现在选中的是队伍{now}，要的是队伍{args.tab}" if args.tab else f"没开打：这个页面有队伍标签（现在选中队伍{now}），给 --tab N")
        X.call("tap", text="开始战斗", roi=START_ROI, force=True)

    if want and not (len(team) == len(want) and all(X.same(a, b) for a, b in zip(want, team))):
        raise RuntimeError(f"没开打，阵容对不上\n  要的: {show_team(want)}\n  现在: {show_team(team)}")
    fire()
    t0, again = time.time(), False
    while time.time() - t0 < 60:
        time.sleep(1.5)
        if any("开始战斗" in t.text for t in X.ocr(START_ROI)):
            if time.time() - t0 > 8 and not again:  # 点击被转场动画吞了，重点一次
                fire()
                again = True
            continue
        r = read_round(X)
        if r is not None:
            break
    else:
        raise RuntimeError("点了「开始战斗」，60 秒没进战斗，画面上有: " + " / ".join(t.text for t in X.ocr())[:200])
    mode = "手动"
    if args.auto:
        for _ in range(5):  # 刚进战斗时面板还没出来
            mode, pos = battle_mode(X)
            if mode == "自动":
                break
            if mode == "手动":
                X.click(*pos, 1.5)
            else:
                time.sleep(1)
        if mode != "自动":
            mode = "⚠ 自动没开成（这关可能没有自动按钮），截图看看"
    else:
        ensure_manual(X)
    print(f"已开打：{f'队伍{args.tab} ' if args.tab else ''}{show_team(team)} | 回合 {r} | {mode}")


def exec_moves(X, moves, r0, record=None, aim=None):
    """按序执行动作；回合一推进就停下，剩下的不做。record 非空时按号位记录执行的动作种类；
    aim 是 [当前目标]，主动切目标后更新。返回 (r0, auto_on)。"""
    auto_on = False
    for tok in moves:
        m = ACT_RE.match(tok)
        if not m:
            raise ValueError(f"看不懂 {tok!r}：号位+动作（4A 3U 1D 2S，4A+ = 点到卡变暗），R/L 切目标，W秒，Ix,y，AUTO，N")
        slot, kind, rep, sym, wait, ix, iy = m.groups()
        if wait:
            time.sleep(float(wait))
            continue
        if ix:
            X.click(int(ix), int(iy), 1.5)
            continue
        if sym in ("R", "L"):
            ok = switch(X, sym)
            if aim is not None:
                aim[0] = read_target(X)
            if record is not None:
                print(f"    切目标 {sym} (ok={ok}) -> {fmt_target(read_target(X))}")
            continue
        if sym == "AUTO":
            mode, btn = battle_mode(X)
            if mode == "自动":
                print("    已经是自动战斗")
            else:
                X.click(*(btn or (675, 656)), 1.5)
                print("    已点击开启自动战斗")
            auto_on = True
            break
        if sym == "N":
            r = wait_next_round(X, r0)
            print("→ " + (f"进入第 {r} 回合" if isinstance(r, int) else f"结算：{battle_result(X)}" if r == "结算" else r or "60 秒内回合没变"))
            if r == "结算":
                break
            r0 = r if isinstance(r, int) else r0
            continue
        r = read_round(X)
        if r0 is not None and r is not None and r != r0:
            print(f"⚠ 回合已推进到 {r}，{tok} 及之后的动作没做")
            break
        slot = int(slot)
        if record is not None:
            record.setdefault(slot, []).append(kind)
        for n in range(8 if rep else 1):
            if rep and not is_lit(read_cards(X)[slot - 1]):
                settle(X)  # 击杀后再动要等动画播完卡才重新亮
                if not is_lit(read_cards(X)[slot - 1]):
                    print(f"{slot}号位已暗，{tok} 共出手 {n} 次")
                    break
            if rep and n and read_round(X) != r0:
                print(f"⚠ 回合已推进，{tok} 停在第 {n} 次")
                break
            attack(X, slot) if kind == "A" else do_move(X, slot, kind)
    return r0, auto_on


def cmd_act(args):
    """按序执行动作；回合一推进就停下，剩下的不做（防止上一回合多点的动作落到下一回合）。"""
    X = device()
    if is_settled(X):
        raise RuntimeError(f"已经在结算页（{battle_result(X)}），没有出手")
    if any(ACT_RE.match(m) and m not in ("AUTO", "N") and m[0] != "W" for m in args.moves):
        ensure_manual(X)
    for _ in range(3):  # 读不到回合数，防越界和 N 都会失效
        r0 = read_round(X)
        if r0 is not None:
            break
        time.sleep(1)
    else:
        print("⚠ 没读到回合数，回合推进时不会自动停")
    aim = [read_target(X)]
    exec_moves(X, args.moves, r0, aim=aim)
    settle(X)
    if is_settled(X):
        if args.moves[-1] != "N":  # N 自己报过了
            print(f"→ 结算：{battle_result(X)}")
        return
    now, stable = read_stable_target(X)
    if "?" not in (aim[0][0], now[0]) and now[0] != aim[0][0]:
        print(f"⚠ 目标从 {aim[0][0]} 变成了 {now[0]}（原目标打死后会自动切到下一个）")
    print(f"回合 {read_round(X)} | 目标 {fmt_target(now)}{'' if stable else '（10 秒了还在变，过会儿再读）'} | {show_cards(X, read_cards(X))}")


def norm_act_tok(tok):
    """act 顺序表里的单个动作归一化：1↑ -> 1U，4↓ -> 4D，2圈 -> 2S。"""
    m = re.fullmatch(r"([1-5])([↑↓圈AUDS])(\+?)", tok)
    return f"{m.group(1)}{SYMBOLS[m.group(2)]}{m.group(3)}" if m else tok


def detect_table_format(text):
    """判断整份文本表是标准列格式（1: 2↑ 3A 5A 4A 1↓ | R@1）还是 act 顺序格式（1: 2A 1U 3D 5U 4D）。"""
    col_sig = act_sig = has_arrows = differs = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        m = re.match(r"(\d+)\s*[:：]\s*(.*)$", line)
        if not m:
            raise ValueError(f"行格式错误: {raw!r}")
        body = m.group(2).strip()
        if "|" in body:
            col_sig = True
            continue
        toks = body.split()
        if any(t in ("-", "—") for t in toks):
            col_sig = True
        if any(re.search(r"[↑↓圈]", t) for t in toks):
            has_arrows = True
        if any(len(re.findall(r"\d+[^\d]+", t)) > 1 or re.match(r"(?:[6-9]|\d{2,})[^\d]", t) for t in toks):
            col_sig = True
        if len(toks) != 5 or any(re.fullmatch(r"[RL]|AUTO|W\d+(?:\.\d+)?|I\d+,\d+|[1-5][↑↓圈AUDS]\+", t) for t in toks):
            act_sig = True
        lead = [t[0] for t in toks if re.fullmatch(r"[1-5][↑↓圈AUDS]", t)]
        if len(lead) != len(set(lead)):
            act_sig = True
        if lead != list("12345"):  # 第 i 格开头正好是 i 时，两种读法得到的动作一模一样
            differs = True
    if col_sig and not act_sig:
        return "table"
    if act_sig and not col_sig:
        return "act"
    if col_sig and act_sig:
        raise ValueError("表格同时包含标准列格式和 act 顺序特征，请用 --table 或 --act 明确指定")
    if not differs:
        return "table"
    # 下面每行都是 5 个开头 1~5 各不相同的单动作，两种读法都通，只能靠约定：注释写了 act 就按 act，
    # 否则带箭头的按列格式（act 顺序表约定用 AUDS 字母写）。中文也算 \w，所以不用 \b
    if re.search(r"(?i)(?<![a-z])act(?![a-z])", "\n".join(ln for ln in text.splitlines() if ln.lstrip().startswith("#"))):
        return "act"
    if has_arrows:
        print("⚠ 每行都是 5 个单动作，两种格式都读得通，按标准列格式解析（箭头只在列格式里用）；是 act 顺序表就加 --act", file=sys.stderr)
        return "table"
    raise ValueError("每行都是 5 个独立动作，无法区分是标准列格式还是 act 顺序格式，请加 --table 或 --act 指定")


def parse_act_table(text):
    turns = {}
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        m = re.match(r"(\d+)\s*[:：]\s*(.+)$", line)
        if not m:
            raise ValueError(f"行格式错误: {raw!r}")
        t = int(m.group(1))
        moves = [norm_act_tok(tok) for tok in m.group(2).split()]
        for tok in moves:
            if not ACT_RE.match(tok) or tok == "N":
                raise ValueError(f"第{t}回合无法解析动作: {tok!r}")
        turns[t] = moves
    return turns


def seq_to_moves(seq, star=None):
    moves, warns = [], ([f"星检测 {star}（play 不自动重开）"] if star else [])
    for a, b in seq:
        if a != "X":
            moves.append(f"{a}{b}")
        elif b in ("R", "L", "AUTO") or b.startswith("I"):
            moves.append(b)
        elif b.startswith("W"):
            ms = int(b[1:])
            if ms > 0:
                moves.append(f"W{ms / 1000:g}")
        elif b == "吕布":  # 真的游戏操作，跳过的话之后全程形态都是错的
            raise ValueError("有 吕布@N（切形态），play 不知道吕布在几号位：改写成 act 顺序表（切形态 = 吕布号位+S，如 3S），或用 V3 跑")
        else:
            warns.append(f"跳过 V3 专用节点 {b}")
    return moves, warns


def load_play_turns(src, fmt=None):
    """读取回合表（标准列格式或 act 顺序格式）或作业站 id / json -> (格式名, {回合: [moves]}, {回合: [warns]})。"""
    p = Path(src)
    if p.is_file() and p.suffix.lower() != ".json":
        text = p.read_text(encoding="utf-8")
        fmt = fmt or detect_table_format(text)
        if fmt == "act":
            return "act顺序表", parse_act_table(text), {}
        kind_name, rows = "标准回合表", parse_table(text)
    else:
        kind_name, rows = "作业JSON", job_turns(load_job(src)[0])
    turns, warns = {}, {}
    for t, seq, star in rows:
        try:
            turns[t], w = seq_to_moves(seq, star)
        except ValueError as e:
            raise ValueError(f"第{t}回合{e}") from None
        if w:
            warns[t] = w
    return kind_name, turns, warns


def parse_round_range(spec, avail, cur=None):
    lo, hi = min(avail), max(avail)
    if not spec:
        return (cur if cur in avail else lo), hi
    if len(spec) == 2 and all(s.isdigit() for s in spec):
        r1, r2 = int(spec[0]), int(spec[1])
    elif len(spec) == 1:
        m = re.fullmatch(r"(\d+)?-(\d+)?", spec[0])
        if m and (m.group(1) or m.group(2)):
            r1 = int(m.group(1)) if m.group(1) else lo
            r2 = int(m.group(2)) if m.group(2) else hi
        elif spec[0].isdigit():
            r1 = r2 = int(spec[0])
        else:
            raise ValueError(f"看不懂回合范围 {spec[0]!r}（写法：1-7 / 20 / 8- / 1 7）")
    else:
        raise ValueError(f"看不懂回合范围 {' '.join(spec)!r}（写法：1-7 / 20 / 8- / 1 7）")
    if r1 > r2:
        raise ValueError(f"起始回合 {r1} 大于结束回合 {r2}")
    return r1, r2


def cmd_play(args):
    """战斗中按回合范围连续执行表格/作业：每回合打印目标血量与卡牌状态，吞点击自动补点，减员即停。"""
    fmt = "act" if args.act else "table" if args.table else None
    kind_name, turns, warns = load_play_turns(args.src, fmt=fmt)
    if not turns:
        raise ValueError("没有读到任何回合")
    if args.dry:
        r_start, r_end = parse_round_range(args.rounds, turns)
        print(f"[{kind_name}] 回合范围 {r_start}..{r_end}（共 {len(turns)} 回合）")
        for r in range(r_start, r_end + 1):
            if r not in turns:
                raise ValueError(f"表里缺少第 {r} 回合")
            w = f"  ⚠ {'；'.join(warns[r])}" if r in warns else ""
            print(f"  T{r}: {' '.join(turns[r])}{w}")
        return

    X = device()
    cur_r = read_round(X) if not args.rounds else None
    r_start, r_end = parse_round_range(args.rounds, turns, cur=cur_r)
    missing = [r for r in range(r_start, r_end + 1) if r not in turns]
    if missing:
        raise ValueError(f"表里缺少回合: {missing}")
    print(f"[{kind_name}] 开始分段执行 T{r_start}..T{r_end}")

    checked_auto, base_gone = False, None
    for r_want in range(r_start, r_end + 1):
        r_cur = None
        for _ in range(15):
            if is_settled(X):
                print(f"[T{r_want}] 结算：{battle_result(X)}")
                return
            r_cur = read_round(X)
            if r_cur == r_want:
                break
            time.sleep(1.5)
        if r_cur != r_want:
            raise RuntimeError(f"期望第 {r_want} 回合，实际读到 {r_cur}，停下检查")

        settle(X, timeout=6)
        if not checked_auto:
            checked_auto = True
            ensure_manual(X)

        cards = read_cards(X)
        tgt = read_target(X)
        states = card_states(X, cards)
        shown = show_cards(X, cards, states)
        print(f"=== T{r_want} 开局 | 目标 {fmt_target(tgt)} | {shown} ===")
        gone = {i for i, st in enumerate(states, 1) if st in ("亡", "退")}
        if base_gone is None:  # 空号位、双蛇合体空出的卡位、play 之前就没了的人读出来都是亡/退，只盯之后新增的
            base_gone = gone
            if gone:
                print(f"    开局已是亡/退的号位 {sorted(gone)} 不算减员（空号位/双蛇/之前就没了）")
        elif gone - base_gone and not args.allow_loss:
            raise RuntimeError(f"T{r_want} 开局检测到新的阵亡/退场 {sorted(gone - base_gone)}号位：{shown}（如属献祭轴可加 --allow-loss）")
        if r_want in warns:
            print(f"    ⚠ {'；'.join(warns[r_want])}")

        moves = turns[r_want]
        print(f"    执行: {' '.join(moves)}")
        slot_kinds = {}
        _, auto_on = exec_moves(X, moves, r_want, record=slot_kinds)
        if auto_on:
            print(f"=== T{r_want} 已切自动战斗，play 结束 ===")
            return

        advanced = False
        for attempt in range(3):
            res = wait_next_round(X, r_want, timeout=60)
            print(f"    等待结果({attempt + 1}): {res}")
            if res == "结算":
                print(f"[T{r_want} 结束] 结算：{battle_result(X)}")
                return
            if isinstance(res, int):
                advanced = True
                break
            settle(X, timeout=4)
            r_now = read_round(X)
            if r_now is not None and r_now != r_want:
                advanced = True
                break
            if is_settled(X):
                print(f"[T{r_want} 结束] 结算：{battle_result(X)}")
                return
            lit = [i + 1 for i, v in enumerate(read_cards(X)) if is_lit(v)]
            if not lit:
                print("    全暗，继续等待敌方回合/结算动画...")
                continue
            print(f"    ⚠ 卡牌 {lit} 仍亮，检查补点...")
            for s in lit:
                kinds = slot_kinds.get(s, [])
                uniq = set(kinds)
                if len(uniq) != 1:
                    raise RuntimeError(f"T{r_want} {s}号位本回合动作 {kinds or '无'} 不唯一且仍亮，停下截图确认")
                k = kinds[0]
                print(f"    补 {s}{k}")
                attack(X, s) if k == "A" else do_move(X, s, k)
        if not advanced:
            raise RuntimeError(f"T{r_want} 多次尝试后仍未推进回合，停下检查")

    settle(X, timeout=6)
    print(f"=== 分段结束 | 当前回合 {read_round(X)} | 目标 {fmt_target(read_target(X))} | {show_cards(X, read_cards(X))} ===")


def same_enemy(a, b):
    """名字和血量上限都对得上；哪边没读出来（? / None）就不比那一项。"""
    return "?" in (a[0], b[0]) or a[0] == b[0] and (not a[1] or not b[1] or a[1][1] == b[1][1])


def cmd_enemies(args):
    """开详情数活着的敌人、读名字，再右切一圈读血量，转回原目标。详情里 敌1..5 的顺序就是 R 切的顺序，
    当前目标名字唯一时每个都能标上 敌N。不靠画面认转回原点：扇翅膀的乌鸦这类一直在动的敌人，同位置画面也对不上。"""
    X = device()
    settle(X)
    with detail(X):
        foes, dead = detail_portraits(X, "敌")
        foes = [(i, detail_name(X, "敌", i)) for i in foes]
    n = len(foes)
    ring, badges = [read_target(X)], [X.call("badges")]
    for _ in range(n - 1):
        switch(X, "R", 1.2)
        ring.append(read_target(X))
        badges.append(X.call("badges"))
    if n > 1:
        switch(X, "R", 1.2)
        if not same_enemy(read_target(X), ring[0]):
            print("⚠ 切了一圈没回到原目标（中间有一下切目标被吞？），下面的顺序可能错位")
    # 当前目标是 敌几：把右切读到的名字和详情顺序对齐，只有一种对法才算数
    offs = [c for c in range(n) if all(same_enemy(ring[k], (foes[(c + k) % n][1], None)) for k in range(n))]
    for k, t in enumerate(ring):
        pos = f"敌{foes[(offs[0] + k) % n][0]}  " if len(offs) == 1 else ""
        print(f"{'当前' if k == 0 else 'R' + str(k)}  {pos}{fmt_target(t)}" + (f"  图标层数 {badges[k]}" if badges[k] else ""))
    if len(offs) != 1:
        print("（对不上是敌几：" + ("当前目标和别的敌人同名，先切到名字唯一的敌人（如 boss）再跑）" if offs else
                                "右切读到的名字和详情不一致，再跑一次）"))
    big = max((t[1][1] for t in ring if t[1]), default=0)
    print(f"共 {n} 个敌人" + (f"（另有阵亡 {dead} 个）" if dead else "") +
          f"，其中血量上限 < {big} 的 {sum(1 for t in ring if t[1] and t[1][1] < big)} 个")


# 战斗页右侧「详情」（倍速上面）：顶部一排敌人头像、底部一排我方，点头像看名字和「技能/状态」页签。不显示血量。
# 开关详情不打断回合、不改当前目标。阵亡的头像变灰（饱和度 0，活着 60 左右）
DETAIL_OPEN, DETAIL_CLOSE, DETAIL_TAB = (679, 607), (25, 65), (605, 401)
DETAIL_X = [110, 240, 370, 500, 630]
DETAIL_Y = {"敌": 260, "我": 1140}
DETAIL_NAME_ROI = [40, 380, 140, 50]
DETAIL_LIST_ROI = [0, 490, 720, 600]  # 状态列表：每条一行「图标 剩余回合：N  来源：谁-【技能】」，下一行是效果
PORTRAIT_DEAD_SAT = 20
PORTRAIT_EMPTY = 60  # 头像框平均灰度低于它 = 这格没人（底色约 40，头像 78 以上）；不满 5 个时头像从左往右排
STATUS_FULL_Y = 950  # 条目标题行在这以下时，效果那行被底部头像挡住，滑上来再读


@contextlib.contextmanager
def detail(X):
    btn = next((t for t in X.ocr([630, 480, 90, 200]) if "详情" in t.text), None)  # 按钮高度随关卡变（演练 607，地下遗迹 559）
    X.click(*((btn.x, btn.y) if btn else DETAIL_OPEN), 2.0)
    if not any("状态" in t.text for t in X.ocr([440, 370, 240, 60])):
        raise RuntimeError("没打开详情，先停在战斗页（我方回合）")
    try:
        yield
    finally:
        X.click(*DETAIL_CLOSE, 1.5)


def detail_portraits(X, side):
    """([活着的号 1~5], 阵亡数)。"""
    y = DETAIL_Y[side]
    vals = [tuple(map(int, v.split(","))) for v in X.call("bright", rois=[[x - 50, y - 70, 100, 140] for x in DETAIL_X]).split()]
    alive = [i for i, (g, sat) in enumerate(vals, 1) if g >= PORTRAIT_EMPTY and sat >= PORTRAIT_DEAD_SAT]
    return alive, sum(1 for g, sat in vals if g >= PORTRAIT_EMPTY and sat < PORTRAIT_DEAD_SAT)


def detail_name(X, side, i):
    X.click(DETAIL_X[i - 1], DETAIL_Y[side], 1.0)
    return next((t.text for t in X.ocr(DETAIL_NAME_ROI) if re.fullmatch(r"[一-鿿]{2,}", t.text)), "?")


def status_page(X):
    """当前这一屏的状态条目 [(标题行 y, (效果, 来源, 剩余回合))]。"""
    items = sorted(X.ocr(DETAIL_LIST_ROI), key=lambda t: t.y)
    heads = [t for t in items if "剩余回合" in t.text]
    is_stack = lambda t, h: t.x < 135 and re.fullmatch(r"\d+", t.text) and h.y - 10 < t.y < h.y + 35  # 图标右下角的层数
    out = []
    for i, h in enumerate(heads):
        y1 = heads[i + 1].y if i + 1 < len(heads) else 10 ** 4
        src = "".join(t.text for t in sorted((t for t in items if abs(t.y - h.y) < 15 and t.x > 300), key=lambda t: t.x))
        eff = "".join(t.text for t in items if h.y + 15 < t.y < y1 - 15 and not is_stack(t, h))
        stack = next((t.text for t in items if is_stack(t, h)), "")
        left = re.sub(r"剩余回合[:：]?", "", h.text).strip() or "-"
        eff, src = re.sub(r"^\d+", "", eff), re.sub(r"^\d*.?源[:：]?", "", src)  # 层数数字偶尔和别的字粘成一个框
        out.append((h.y, (eff + (f" ×{stack}层" if stack else ""), src, left)))
    return out


def same_status(a, b):
    """同一条在两屏里 OCR 会差一两个字（桃花落/桃化落），按相似度比；效果那行有一边没读到（贴着框边）时只比来源和剩余回合。"""
    sim = lambda p, q: difflib.SequenceMatcher(None, p, q).ratio() >= 0.75
    return a[2] == b[2] and sim(a[1], b[1]) and (not a[0] or not b[0] or sim(a[0], b[0]))


def read_statuses(X):
    """换人后列表停在上一个人滑到的位置，先滑回顶部；再慢慢往上滑（每次约 1.6 条，一屏完整的有 3 条，前后两屏必有重叠）拼起来。"""
    texts = lambda: [s for _, s in status_page(X)]
    for _ in range(4):
        before = texts()
        X.swipe(360, 600, 360, 1000, ms=300, wait=1.0)
        if texts() == before:
            break
    acc, last = [], None
    for _ in range(10):
        page = status_page(X)
        if last and [s for _, s in page] == [s for _, s in last]:  # 滑不动了，到底：被挡住的那条也只能这样记下
            acc += [s for y, s in page if y > STATUS_FULL_Y]
            break
        new = [s for y, s in page if y <= STATUS_FULL_Y]
        k = next((k for k in range(min(len(acc), len(new)), 0, -1)
                  if all(same_status(a, b) for a, b in zip(acc[-k:], new[:k]))), 0)
        for i in range(k):  # 重叠部分里之前没读到效果的，用这一屏的补上
            if not acc[len(acc) - k + i][0]:
                acc[len(acc) - k + i] = new[i]
        acc += new[k:]
        if len(page) < 3 and not any(y > STATUS_FULL_Y for y, _ in page):
            break  # 不满一屏，不用滑；满屏时下一条可能刚好在框外，不能凭「最后一条没被挡」判断到底
        last = page
        X.swipe(360, 900, 360, 700, ms=1200, wait=1.2)
    uniq = []  # 重叠没对上时同一条会记两次；完全相同的两条状态很少见，宁可合掉
    for s in acc:
        if not any(same_status(s, u) for u in uniq):
            uniq.append(s)
    return [f"{eff or '?'}（{src}，剩 {left} 回合）" for eff, src, left in uniq]


def cmd_status(args):
    """开「详情」：列出敌人（和 --ours 时我方）每个人的名字和身上的状态（buff/debuff/标记），阵亡的只计数，最后关掉详情。
    当前目标名字在场上唯一时，敌人标上从当前目标右切几下（详情 敌1..5 的顺序就是 R 切的顺序，跳过阵亡的）。"""
    X = device()
    cur = read_target(X)[0]
    with detail(X):
        for side in ["敌", "我"] if args.ours else ["敌"]:
            alive, dead = detail_portraits(X, side)
            rows = []
            for i in alive:
                name = detail_name(X, side, i)
                X.click(*DETAIL_TAB, 0.8)
                rows.append((i, name, read_statuses(X)))
            names = [r[1] for r in rows]
            c = names.index(cur) if side == "敌" and names.count(cur) == 1 else None
            for k, (i, name, sts) in enumerate(rows):
                pos = "" if c is None else " 当前" if k == c else f" R{(k - c) % len(rows)}"
                print(f"{side}{i}{pos} {name}: {'；'.join(sts) if sts else '无状态'}")
            if side == "敌" and c is None and rows:
                print(f"（当前目标 {cur} 不唯一或没读到，标不出 R 几；要对位置先切到 boss 或跑 enemies）")
            if dead:
                print(f"{side}方阵亡 {dead} 个（头像灰）")


def main():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", line_buffering=True)
    ap = argparse.ArgumentParser(prog="copilot.py", description="MaaYuan 作业工具")
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("search", help="在作业站搜索（关卡名/标题/密探名）")
    p.add_argument("keyword")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--order", default="hot", help="hot / id / views")
    p.add_argument("--box", metavar="账号", help="每份作业后面标出这个号缺谁、星级/命盘不够（maa.py box 登记过的号）")
    p.set_defaults(func=cmd_search)
    p = sp.add_parser("box", help="逐人对照作业/攻略表的星级、命盘要求和某个号的 box")
    p.add_argument("account")
    p.add_argument("src", nargs="+", help="作业站 id / 本地 json / 已装作业名 / 带「# 号位」表头的回合表")
    p.set_defaults(func=cmd_box)
    p = sp.add_parser("get", help="下载作业，保存 actions 为 pipeline json")
    p.add_argument("id")
    p.add_argument("-o", "--out")
    p.set_defaults(func=cmd_get)
    p = sp.add_parser("install", help="导入作业到 MaaYuan（同 GUI 神秘代码导入，可用自动编队）")
    p.add_argument("id")
    p.add_argument("--delay", type=int, default=0, help="每个行动/回合开始后多等的毫秒数（点击被吞时用）")
    p.set_defaults(func=cmd_install)
    p = sp.add_parser("build", help="把回合表编译成作业 pipeline json")
    p.add_argument("table")
    p.add_argument("-o", "--out")
    p.add_argument("--stage", help="重开/胜利后继续时怎么回到关卡：洞窟左 / 洞窟右 / 白鹄，或关卡名（OCR 找）；不给则重开后停下")
    p.add_argument("--show", action="store_true", help="打印每回合动作顺序以便核对")
    p.add_argument("--install", action="store_true", help="直接装进 MaaYuan（阵容取自表头「# 号位:」），可用自动编队")
    p.add_argument("--delay", type=int, default=0, help="同 install --delay")
    p.set_defaults(func=cmd_build)
    p = sp.add_parser("table", help="把作业还原成回合表（作业站 id 或本地 json）")
    p.add_argument("src")
    p.add_argument("-o", "--out")
    p.set_defaults(func=cmd_table)
    p = sp.add_parser("diff", help="逐回合比对自己的回合表和参考作业")
    p.add_argument("table")
    p.add_argument("ref", help="作业站 id 或本地 json")
    p.add_argument("--wait", action="store_true", help="等待也参与比对")
    p.set_defaults(func=cmd_diff)
    p = sp.add_parser("ops", help="从 operators.md 摘出阵容里这几个密探的出手规律（读攻略表查错用）")
    p.add_argument("names", nargs="+", help="密探名，或作业 id / 回合表 .txt / 作业 json（取其阵容）")
    p.set_defaults(func=cmd_ops)
    p = sp.add_parser("selfcheck", help="拿作业站最新作业核对 build 的常量（作业站更新生成器后跑一下）")
    p.add_argument("-n", type=int, default=200, help="拉多少份最新作业")
    p.add_argument("--top", type=int, default=20, help="最多列出多少种差异")
    p.set_defaults(func=cmd_selfcheck)
    p = sp.add_parser("team", help="读关卡页当前队伍（按号位）；--tab N 先选中队伍 N 的标签并确认；--set 整队换人")
    p.add_argument("--tab", type=int, choices=(0, 1, 2, 3), help="从左到右第几个队伍标签；0 = 这个关卡页没有标签（只和 --set 一起用）")
    p.add_argument("--set", nargs="+", metavar="密探", help="整队换成这几个人（按号位顺序，第一个是队长）：撤掉多余的、补上缺的、排好号位。必须同时给 --tab")
    p.set_defaults(func=cmd_team)
    p = sp.add_parser("pick", help="往当前队伍补人，不清空（已在队里的跳过）；从关卡页或编队页开始")
    p.add_argument("names", nargs="+")
    p.set_defaults(func=cmd_pick)
    p = sp.add_parser("order", help="拖动排号位：按给的顺序排前几位，只给一个名字 = 换队长")
    p.add_argument("names", nargs="+")
    p.set_defaults(func=cmd_order)
    p = sp.add_parser("start", help="手动开打：选好队伍标签、核对阵容再点「开始战斗」，进了战斗才返回；对不上就不点")
    p.add_argument("--tab", type=int, choices=(0, 1, 2, 3), required=True, help="用哪支队伍（从左到右）；0 = 这个关卡页没有标签")
    p.add_argument("--team", nargs="+", metavar="阵容", help="按号位核对：密探名，或作业 id / 回合表 .txt；不给就只打印")
    p.add_argument("--auto", action="store_true", help="进战斗后开自动（默认切到手动）")
    p.set_defaults(func=cmd_start)
    p = sp.add_parser("act", help="战斗中逐个执行动作：4A 3U 1D 2S（号位+动作）、4A+（点到卡变暗）、R/L 切目标、W秒、Ix,y、AUTO、N 等下一回合")
    p.add_argument("moves", nargs="*")
    p.set_defaults(func=cmd_act)
    p = sp.add_parser("play", help="战斗中按回合范围连续执行表格/作业（兼容标准列格式、act顺序表、作业id/json），自动补吞点击、减员即停")
    p.add_argument("src", help="回合表 .txt、作业站 id、已装作业名，或本地 json")
    p.add_argument("rounds", nargs="*", help="回合范围：1-7 / 20 / 8- / 1 7（省略=从当前回合跑到末尾）")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--act", action="store_true", help="强制按 act 顺序表解析（1: 2A 1U ...）")
    g.add_argument("--table", action="store_true", help="强制按标准列格式解析（1: 2↑ 3A ...）")
    p.add_argument("--allow-loss", action="store_true", help="检测到阵亡/退场不中止（献祭轴用）")
    p.add_argument("--dry", action="store_true", help="只解析并打印每回合动作，不操作设备")
    p.set_defaults(func=cmd_play)
    p = sp.add_parser("enemies", help="战斗中开详情数敌人、右切一圈，列出每个敌人的名字、血量和敌N，停回原目标")
    p.set_defaults(func=cmd_enemies)
    p = sp.add_parser("status", help="战斗中开「详情」，列出每个敌人身上的状态（buff/标记）和阵亡数；不读血量")
    p.add_argument("--ours", action="store_true", help="我方也列")
    p.set_defaults(func=cmd_status)
    args = ap.parse_args()
    try:
        args.func(args)
    except ValueError as e:
        sys.exit(f"表格错误: {e}")
    except RuntimeError as e:
        sys.exit(f"✗ {e}")


if __name__ == "__main__":
    main()
