"""代号鸢自动装星石：按作业 opers[] 的星石要求或手动指定，给密探装主星/辅星。

先用星石方案（按方案里的三颗星石比对，不看方案名），没有对得上的再逐个节点单独装；
本队在用的就换下一个，其余直接装。装完逐个节点核对，最后汇总每人带了什么星石。
通过 maa.py 的 daemon 操作设备（坐标 720x1280），只用标准库。用法见 references/xingshi.md。
"""
import argparse
import functools
import itertools
import re
import sys
import time
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import maa  # noqa: E402
from copilot import load_opers, operators  # noqa: E402

ANY = ("", "任意", "不限", "-", "*")
PAGES = [  # 按顺序匹配，浮层在前
    ("密码", r"二级密码"), ("替换确认", r"是否确定替换"), ("筛选", r"属性类型"), ("详情", r"培养"),
    ("选择", r"可选[主辅]星"), ("方案", r"当前密探"), ("命盘", r"星石方案"), ("密探", r"密探列表"),
    ("编队", r"备选角色"), ("关卡", r"开始战斗"),
]
SLOT_X = {"主星": 307, "辅星": 509}  # 命盘页底部两个星石槽，y=1084
CANCEL, CONFIRM = (207, 770), (500, 770)  # 替换确认弹窗
TOAST = r"无法|没有|不足|未解锁"  # 装不上时的提示
OCR_RE = re.compile(r"^(.*?)\s*点(-?\d+),(-?\d+)\s+框(-?\d+),(-?\d+),(\d+),(\d+)\s+([\d.]+)$")
CFG = None


class T(NamedTuple):
    text: str
    x: int  # 中心点
    y: int
    x0: int = None  # 框的左右边（ocr 读出来的才有）
    x1: int = None


class Star(NamedTuple):
    name: str
    attrs: str


class Row(NamedTuple):  # 方案页一行 / 选择星石列表一行
    bx: int
    by: int
    stars: list
    level: int = 0


class Node(NamedTuple):
    title: str
    pt: tuple
    main: Star
    assist: Star
    locked: bool


# ---------------------------------------------------------------- 设备

def call(cmd, **p):
    res = maa.request(CFG, cmd, {k: v for k, v in p.items() if v is not None})
    if not res.get("ok", True):
        raise RuntimeError(f"{cmd} 失败: {res.get('error')}")
    return res.get("out")


def tap(text, roi=None):
    out = call("tap", text=text, roi=roi)
    if out.startswith("未找到"):  # tap 找不到不算出错，这里要停，别在错的页面上接着点
        raise RuntimeError(f"没找到「{text}」")
    return out


def ocr(roi=None):
    out = []
    for ln in call("ocr", roi=list(roi) if roi else None).splitlines():
        m = OCR_RE.match(ln.strip())
        if m:
            bx, bw = int(m.group(4)), int(m.group(6))
            out.append(T(norm(m.group(1)), int(m.group(2)), int(m.group(3)), bx, bx + bw))
    return out


def click(x, y, wait=1.0):
    call("click", x=x, y=y)
    time.sleep(wait)


def swipe(x1, y1, x2, y2, ms=800, wait=1.5):
    call("swipe", x1=x1, y1=y1, x2=x2, y2=y2, ms=ms)
    time.sleep(wait)


def back(wait=1.2):
    call("key", key="back")
    time.sleep(wait)


def page():
    items = ocr()
    s = " ".join(t.text for t in items)
    return next((name for name, pat in PAGES if re.search(pat, s)), None), items


def wait_page(names, timeout=6):
    """等到 names 里的某个页面出现（切页有动画），超时返回最后看到的。"""
    end = time.time() + timeout
    while True:
        pg, items = page()
        if pg in names or time.time() > end:
            return pg, items
        time.sleep(0.5)


def ensure_mingpan():
    last = None
    for _ in range(8):
        pg, _ = page()
        if pg == "命盘":
            return
        if pg != last:  # 装上后游戏会自己退回命盘页，同一页面连续看到两次才按返回，免得多退一层
            last = pg
            time.sleep(1)
        elif pg in ("替换确认", "密码"):
            click(*CANCEL)
        else:
            back()
    raise RuntimeError("回不到命盘页")


# ---------------------------------------------------------------- 名字/词条匹配

def norm(s):
    return s.replace("値", "值").replace("：", ":").strip()


@functools.lru_cache(None)
def known_names():
    return frozenset(operators())


def same(a, b):
    """名字比对；3 字以上允许错一个字（OCR 常把「酆」读成「鄂」）。
    两个都是现成的密探名就不容错：酆公玖/酆公珠、诸葛亮/诸葛诞/诸葛瑾、夏侯惇/夏侯渊 只差一个字，是不同的人。"""
    a, b = norm(a), norm(b)
    if a == b:
        return True
    if not (len(a) == len(b) >= 3 and sum(x != y for x, y in zip(a, b)) <= 1):
        return False
    ops = known_names()
    return not (a in ops and b in ops)


def in_team(name, team):
    return team is None or any(same(name, t) for t in team)  # 不知道队伍时当作队友，不借


def is_attr(spec):
    """星石名都是两个字，更长的当词条（如「阳属性增伤」）。"""
    return len(spec) > 2


def match(spec, star):
    return bool(star.name or star.attrs) and (norm(spec) in star.attrs if is_attr(spec) else same(spec, star.name))


def assign(specs, stars):
    """要求 -> 星石的最大匹配，返回 {要求下标: 星石下标}。"""
    best = {}
    pool = list(range(len(stars))) + [None] * len(specs)
    for perm in set(itertools.permutations(pool, len(specs))):
        m = {i: j for i, j in enumerate(perm) if j is not None and match(specs[i], stars[j])}
        if len(m) > len(best):
            best = m
    return best


def clean(specs):
    return [norm(s) for s in specs or [] if norm(s) not in ANY]


# ---------------------------------------------------------------- 导航

STAGE_SLOT_X0 = [20, 150, 280, 410, 540]  # 关卡页 5 个号位名字的 OCR 框左边，宽 130
STAGE_SLOT_PAD = 10  # 名字框允许超出本格多少


def in_slot(t, x0):
    """名字框整个落在 x0 这一格里。只看中心点不行：队长的框会偏宽（赵云 107~226，中心 166），被当成 2 号位的人；
    两个 2 字名连读（孟获庞羲）也会冒充一个名字。"""
    return x0 - STAGE_SLOT_PAD <= t.x0 and t.x1 <= x0 + 130 + STAGE_SLOT_PAD


def stage_team(items):
    """关卡页队伍那一排名字，从左到右（队员总是靠左排，下标就是号位）。整行 OCR 会把相邻名字连成一串
    （「吕布董奉诸葛亮」），所以只用整屏结果定出那一行的 y（普通关卡 y≈990，家具历险出战页更低，密探演练更高 y≈891），再按号位分别框住读。
    演练那一行下面紧跟着一行长的 buff 说明，y<940 时只认 2~4 字的短名字。"""
    # 卡面上竖排的「觉醒」「队长」也在这个高度，会冒充名字行：竖排每字宽约 12，横排名字约 21
    row = [t for t in items if t.x1 - t.x0 >= 16 * len(t.text)]
    ys = sorted(t.y for t in row if (940 <= t.y <= 1130 and re.fullmatch(r"[一-鿿]{2,}", t.text))
                or (860 <= t.y < 940 and re.fullmatch(r"[一-鿿]{2,4}", t.text)))
    if not ys:
        return []
    team = []
    for x0 in STAGE_SLOT_X0:
        # 整屏里这一格单独读出来的名字优先：单框住一格反而会读错（董奉→「净串」）
        names = [t for t in items if abs(t.y - ys[0]) < 16 and in_slot(t, x0) and re.fullmatch(r"[一-鿿]{2,4}", t.text)] \
            or [t for t in ocr([x0, ys[0] - 16, 130, 32]) if re.fullmatch(r"[一-鿿]{2,4}", t.text)]
        if not names:
            break
        team.append(max(names, key=lambda t: len(t.text)))
    return team


def current_tab():
    """关卡页选中的是队伍几；没有队伍标签的页面返回 None。"""
    return int(call("tab")) or None


def restore_tab(tab):
    """看过密探详情页再退回关卡页，游戏会把标签跳回上次开打的那支队伍，直接开打就用错队。选回原来的。"""
    if tab is None or current_tab() == tab:
        return
    out = call("run", task="选队伍", override=maa.team_nodes(tab))
    if "成功" not in out:
        raise RuntimeError(f"队伍标签跳走了，选不回队伍{tab}，开打前先手动选: {out}")
    print(f"（队伍标签跳走了，已选回队伍{tab}）")


def agent_is(target):
    """密探页左上竖排的名字；刚切过来时全屏 OCR 常读不出，单独框住读两次。"""
    for _ in range(2):
        if any(target in t.text or same(t.text, target) for t in ocr([0, 250, 250, 400])):
            return True
        time.sleep(0.5)
    return False


def title_is(target):
    """命盘页顶部「命盘 <密探名>」的名字；整屏 OCR 偶尔只读出后一个字（卢植→「植」），单独框住标题再读两次。"""
    for _ in range(2):
        if any(target in t.text or same(t.text, target) for t in ocr([380, 90, 150, 60])):
            return True
        time.sleep(0.5)
    return False


def goto(target):
    """从关卡页/编队页/密探页/命盘页等走到 target 的命盘页。"""
    steps = unknown = 0
    for _ in range(40):
        pg, items = page()
        unknown = unknown + 1 if pg is None else 0
        if pg == "命盘":
            if any(same(t.text, target) for t in items if 380 <= t.x <= 520 and 90 <= t.y <= 145) or title_is(target):
                return
            back()
        elif pg in ("方案", "选择", "详情", "筛选"):
            back()
        elif pg in ("替换确认", "密码"):
            click(*CANCEL)
        elif pg == "密探":
            if agent_is(target):
                click(610, 1040, 2.0)
                continue
            if steps >= 18:
                raise RuntimeError(f"左右切了 {steps} 次都没找到 {target}，不在这个编队里？")
            click(*((690, 640) if steps < 5 else (25, 640)), wait=1.5)  # 先往右找 5 个，再往左
            steps += 1
        elif pg == "编队":
            call("swipe", x1=85, y1=440, x2=85, y2=440, ms=1500)  # 长按 1 号位进密探页
            time.sleep(2)
        elif pg == "关卡":
            row = stage_team(items)
            leader = next((t for t in items if t.text == "队长"), None)  # 有的出战页卡片下不显示名字（家具历险爱拼才会赢）
            if row:
                click(row[0].x, 960, 2.0)
            elif leader:
                click(leader.x + 33, leader.y + 120, 2.0)  # 「队长」竖排在 1 号位卡片左上角
            else:
                raise RuntimeError("关卡页上没读到队伍")
        elif unknown < 4:  # 切页动画中
            time.sleep(1)
        else:
            raise RuntimeError("不认识当前画面，先停在关卡页、编队页或该密探的密探页/命盘页")
    raise RuntimeError(f"没走到 {target} 的命盘页")


# ---------------------------------------------------------------- 命盘页

def read_nodes():
    """逐个点「生效中」节点，读底部主星槽/辅星槽和汇总。"""
    pg, items = page()
    if pg != "命盘":
        raise RuntimeError(f"不在命盘页（{pg}）")
    nodes, prev = [], None
    for a in sorted((t for t in items if t.text == "生效中"), key=lambda t: (t.y, t.x)):
        title = next((t.text for t in items if abs(t.x - a.x) < 70 and a.y - 85 < t.y < a.y - 25 and len(t.text) >= 2), "?")
        for _ in range(3):  # 底部刷新慢时会读到上一个节点
            click(a.x, a.y, 0.8)
            bot = ocr([0, 940, 720, 270])
            sig = [t.text for t in bot]
            if sig != prev:
                break
        prev = sig

        def slot(x0, x1, label):
            name = next((t.text for t in bot if x0 <= t.x <= x1 and 1110 <= t.y <= 1155 and "级" not in t.text), "")
            attrs = "".join(t.text.split(":", 1)[1] for t in bot if t.text.startswith(label + ":"))
            return Star(name, attrs)

        main, assist = slot(250, 365, "主星"), slot(450, 570, "辅星")
        locked = not assist.name and "点" in call("find", template="星石槽锁.png", roi=[440, 1030, 140, 110])
        nodes.append(Node(title, (a.x, a.y), main, assist, locked))
    if not nodes:
        raise RuntimeError("命盘页没有「生效中」的节点")
    return nodes


def slots(nodes, kind):
    """(节点, 星石) 列表；锁住的辅星槽不算。"""
    return [(n, n.main if kind == "主星" else n.assist) for n in nodes if kind == "主星" or not n.locked]


# ---------------------------------------------------------------- 装备

def try_equip(x, y, me, team, tried, allow_self, label):
    """点「装备/替换」，处理替换确认弹窗。返回 True=已装上。"""
    click(x, y, 0.5)
    for _ in range(4):
        items = ocr([0, 450, 720, 400])
        if any("是否确定替换" in t.text for t in items):
            break
        toast = next((t.text for t in items if re.search(TOAST, t.text)), None)
        if toast:  # 如「XX无法使用当前方案中的天机」「XX没有解锁足够的辅星格子」，整套都没装
            print(f"  {label}：{toast}")
            return False
        time.sleep(0.4)
    else:
        print(f"  {label}：已装备")
        return True
    text = "".join(t.text for t in sorted(items, key=lambda t: t.y) if 520 < t.y < 740 and t.text not in ("取消", "确定"))
    holders = re.findall(r"已装备(.+?)的", text)
    others = [h for h in holders if not same(h, me)]
    mates = [h for h in others if in_team(h, team)]
    if text in tried or not holders or (not allow_self and len(others) < len(holders)) or mates:
        if text not in tried:
            print(f"  {label}：" + (("本队在用" if mates else "自己别的节点在用") if holders else f"弹窗没读出持有人（{text}）") + "，换下一个")
        tried.add(text)  # 同名星石/方案靠弹窗里的持有人区分，见过的不再试
        click(*CANCEL)
        return False
    click(*CONFIRM, wait=1.5)
    print(f"  {label}：已装备")
    return True


def plan_rows(items):
    """方案页：「装备」按钮同高是方案名，+115 是三颗星石名，+175/+205 是各自词条。"""
    rows = []
    for b in sorted(items, key=lambda t: t.y):
        if b.text != "装备" or b.x < 540 or not 250 <= b.y <= 1050:
            continue
        cols = [[[], []] for _ in range(3)]
        for t in items:
            c = 0 if t.x < 260 else 1 if t.x < 470 else 2
            if b.y + 90 <= t.y <= b.y + 140 and re.fullmatch(r"[一-鿿]{1,3}", t.text) and "级" not in t.text:
                cols[c][0].append(t.text)
            elif b.y + 150 <= t.y <= b.y + 230 and "+" in t.text:
                cols[c][1].append(t.text)
        rows.append(Row(b.x, b.y, [Star("".join(n), "".join(a)) for n, a in cols]))
    return rows


def list_rows(items):
    """选择星石页（旧布局）：每行右侧「替换/装备」，名字在按钮左上方 ~24，词条在按钮左侧同高及下一行。"""
    rows = []
    for b in sorted(items, key=lambda t: t.y):
        if b.text not in ("替换", "装备") or b.x < 540 or not 500 <= b.y <= 1230:
            continue
        name = "".join(t.text for t in items if 150 <= t.x <= 320 and b.y - 45 <= t.y <= b.y - 8 and "+" not in t.text)
        attrs = "".join(t.text for t in items if t.x < 540 and b.y - 15 <= t.y <= b.y + 50 and "+" in t.text)
        level = next((int(m.group(1) or 1) for t in items if t.x < 200 and b.y - 55 <= t.y <= b.y - 20
                      for m in [re.fullmatch(r"(\d*)级", t.text)] if m), 0)  # 「1级」的 1 常读不出来
        rows.append(Row(b.x, b.y, [Star(name, attrs)], level))
    return rows


def scan(roi, parse, want, swipe_args, me, team, allow_self, label_kind):
    """当前列表从上往下找 want(row) 的行，逐个试装；滑到底（画面不变）或出现 1 级星石为止。"""
    tried, prev = set(), None
    for _ in range(30):
        items = ocr(roi)
        for row in parse(items):
            if row.level == 1:  # 星石按等级从高到低排，1 级的没人用，后面也都是 1 级
                return False
            label = " ".join(s.name or s.attrs or "空" for s in row.stars)
            if want(row) and try_equip(row.bx, row.by, me, team, tried, allow_self, f"{label_kind}[{label}]"):
                return True
        sig = [t.text for t in items]
        if sig == prev:
            return False
        prev = sig
        swipe(*swipe_args)
    return False


def equip_plan(kind, specs, me, team, cap):
    """cap = 可用槽数：有锁住的辅星槽时，星石数超过它的方案会提示「没有解锁足够的辅星格子」。"""
    click(367, 688, 0)
    for _ in range(10):
        if any(t.text.startswith("当前密探") for t in ocr([0, 100, 720, 80])):
            break
        time.sleep(0.5)
    else:
        ensure_mingpan()
        return False
    tap(f"^{kind}方案$", roi=[0, 170, 720, 60])
    time.sleep(1.2)
    ok = scan([0, 230, 720, 1050], plan_rows,
              lambda r: len(assign(specs, r.stars)) == len(specs) and sum(bool(s.name) for s in r.stars) <= cap,
              (300, 1000, 300, 400), me, team, True, f"{kind}方案")
    ensure_mingpan()
    return ok


def apply_filter(spec):
    """辅星按词条找时用「筛选」的属性类型缩小范围（离开列表会自动重置）。"""
    tap("^筛选$", roi=[540, 400, 180, 90])
    wait_page(("筛选",))
    chips = [t for t in ocr([0, 380, 720, 360]) if len(t.text) >= 2 and t.text in spec]
    if chips:
        c = max(chips, key=lambda t: len(t.text))
        click(c.x, c.y, 0.4)
    click(504, 950, 0.5)
    wait_page(("选择",))


def equip_single(kind, node, spec, me, team):
    click(*node.pt, wait=0.8)
    click(SLOT_X[kind], 1084, 0.5)
    pg, items = wait_page(("详情", "选择", "密码"))
    if pg == "详情":  # 槽里已有星石：先弹它的详情
        tap("^替换$")
        time.sleep(0.5)
        pg, items = wait_page(("选择",))
    if pg != "选择":
        ensure_mingpan()
        return False
    if any(t.text == "切换旧布局" for t in items):  # 旧布局每行直接显示名字、词条和「替换」按钮
        tap("^切换旧布局$")
        for _ in range(8):
            if any(t.text == "切换新布局" for t in ocr([300, 400, 300, 100])):
                break
            time.sleep(0.5)
    if is_attr(spec):
        apply_filter(spec)
    ok = scan([0, 480, 720, 800], list_rows, lambda r: match(spec, r.stars[0]),
              (300, 1150, 300, 650), me, team, False, f"{node.title}{kind}")
    if not ok:
        print(f"  {node.title}{kind}：列表里没有能用的「{spec}」（1 级的不算）")
    ensure_mingpan()
    return ok


EQUIPPED = {}  # 密探 -> 装完后带的星石，给 run 汇总用


def equip_person(me, want, team):
    """want = {"主星": [...], "辅星": [...]}，返回还缺的 {kind: [spec]}。"""
    print(f"== {me}：" + "；".join(f"{k} {' '.join(v)}" for k, v in want.items() if v))
    goto(me)
    nodes = read_nodes()
    for kind, specs in want.items():
        if not specs or len(assign(specs, [s for _, s in slots(nodes, kind)])) == len(specs):
            continue
        if equip_plan(kind, specs, me, team, len(slots(nodes, kind))):
            nodes = read_nodes()
        ss = slots(nodes, kind)
        m = assign(specs, [s for _, s in ss])
        used = set(m.values())
        free = sorted((j for j in range(len(ss)) if j not in used), key=lambda j: bool(ss[j][1].name))  # 空槽优先
        for i in (i for i in range(len(specs)) if i not in m):
            # 装不上说明列表里没有可用的，换槽也一样，槽留给下一个要求
            if free and equip_single(kind, ss[free[0]][0], specs[i], me, team):
                free.pop(0)
        nodes = read_nodes()
    missing = {}
    for n in nodes:
        a = "锁" if n.locked else f"{n.assist.name or '空'}({n.assist.attrs})"
        print(f"  {n.title}: 主星 {n.main.name or '空'}({n.main.attrs})  辅星 {a}")
    for kind, specs in want.items():
        m = assign(specs, [s for _, s in slots(nodes, kind)])
        lack = [s for i, s in enumerate(specs) if i not in m]
        if lack:
            missing[kind] = lack
            print(f"  缺{kind}: {' '.join(lack)}")
    if not missing:
        print("  ✓ 全部满足")
    names = lambda stars: " ".join(s.name or "空" for s in stars)
    EQUIPPED[me] = f"主星 {names(n.main for n in nodes)} | 辅星 " + " ".join("锁" if n.locked else n.assist.name or "空" for n in nodes)
    return missing


# ---------------------------------------------------------------- 命令

def run(people, team):
    status = call("status")
    if "运行中" in status:
        sys.exit(f"有任务在跑，先等它结束: {status}")
    pg, items = page()
    tab = current_tab() if pg == "关卡" else None
    if pg == "关卡":  # 按编队顺序装，少切几次人
        order = [t.text for t in stage_team(items)]
        team = team + [n for n in order if not in_team(n, team)]
        people.sort(key=lambda p: next((i for i, n in enumerate(order) if same(n, p[0])), 99))
    if not team:
        team = None
        print("⚠ 不知道队伍（没从关卡页开始也没给 --team），别人身上的星石一律不借")
    report = {}
    for me, want in people:
        if pg == "关卡" and order and not any(same(n, me) for n in order):  # 卡片下没名字的出战页读不出 order，交给 goto 找
            report[me] = "不在当前编队"
            print(f"== {me}：不在当前编队，跳过")
            continue
        try:
            report[me] = equip_person(me, want, team)
        except RuntimeError as e:
            report[me] = str(e)
            print(f"  ✗ {e}")
    if pg == "关卡":  # 从关卡页开始的，退回去，接着就能跑 V3
        for _ in range(6):
            cur, _ = page()
            if cur == "关卡":
                break
            back()
            end = time.time() + 5  # 切页动画慢时别急着再按：多退的一下会退出关卡
            while time.time() < end and page()[0] in (cur, None):
                time.sleep(0.5)
        restore_tab(tab)
    print("\n== 汇总")
    for me, lack in report.items():
        print(f"{me}: " + (f"✗ {lack}" if isinstance(lack, str) else
                           "；".join([EQUIPPED[me]] + [f"缺{k} {' '.join(v)}" for k, v in lack.items()])))


def cmd_job(args):
    opers = [o for o in load_opers(args.id) if o["name"] != "-"]
    only = [n for n in re.split(r"[,，]", args.only or "") if n]
    people = []
    for o in opers:
        want = {"主星": clean(o.get("disc_star_stones")), "辅星": clean(o.get("disc_assist_stars"))}
        if only and not any(same(o["name"], n) for n in only):
            continue
        print(f"{o['name']}: 主星 {' '.join(want['主星']) or '不限'} | 辅星 {' '.join(want['辅星']) or '不限'}")
        if want["主星"] or want["辅星"]:
            people.append((o["name"], want))
    if not people:
        print("没有要装的：作业没写星石要求，去攻略的练度表抄（copilot.md 第 4 节「核对」）")
    elif not args.dry:
        run(people, [o["name"] for o in opers])


def cmd_set(args):
    want = {"主星": clean(re.split(r"[,，]", args.main or "")), "辅星": clean(re.split(r"[,，]", args.assist or ""))}
    run([(args.name, want)], [n for n in re.split(r"[,，]", args.team or "") if n])


def main():
    global CFG
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", line_buffering=True)
    ap = argparse.ArgumentParser(prog="xingshi.py", description="代号鸢自动装星石")
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("job", help="按作业的星石要求给阵容里每个人装")
    p.add_argument("id", help="作业站 id、build --install 过的表格名、回合表 .txt，或本地作业 json")
    p.add_argument("--only", help="只装这些人，逗号分隔")
    p.add_argument("--dry", action="store_true", help="只列出要求，不操作")
    p.set_defaults(func=cmd_job)
    p = sp.add_parser("set", help="手动指定：set 赵云 --main 天府,武曲,破军 --assist 解神,阳属性增伤；都不给=只看当前星石")
    p.add_argument("name")
    p.add_argument("--main", help="主星，逗号分隔，「任意」=不限")
    p.add_argument("--assist", help="辅星名或词条，逗号分隔")
    p.add_argument("--team", help="本队成员（逗号分隔），从关卡页开始时自动读取")
    p.set_defaults(func=cmd_set)
    args = ap.parse_args()
    CFG = maa.load_cfg()
    try:
        args.func(args)
    except (RuntimeError, ValueError) as e:
        sys.exit(f"✗ {e}")


if __name__ == "__main__":
    main()
