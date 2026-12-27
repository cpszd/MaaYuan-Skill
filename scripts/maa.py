"""MaaFramework 命令行桥：让 agent 通过本机 MaaFramework 项目（如 MaaYuan）操作游戏。

客户端只用标准库；首次调用会用项目自带的 python 拉起常驻 daemon（持有 ADB 连接、资源和 agent）。
用法见 SKILL.md，或 `python maa.py -h`。
"""
import argparse
import collections
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HOME = Path(os.environ.get("MAA_SKILL_HOME", Path.home() / ".maa-skill"))
CFG_FILE = HOME / "config.json"
SKILL_BUNDLE = Path(__file__).resolve().parent.parent / "bundle"  # 随 skill 分发的通用修复
DEFAULT_PORT = 48765


def load_cfg():
    if not CFG_FILE.exists():
        sys.exit("未配置项目。先运行: maa.py setup <项目目录>")
    return json.loads(CFG_FILE.read_text(encoding="utf-8"))


def deep_merge(a, b):
    for k, v in b.items():
        if isinstance(v, dict) and isinstance(a.get(k), dict):
            deep_merge(a[k], v)
        else:
            a[k] = v
    return a


TAB_X = {1: 85, 2: 202, 3: 316}  # 关卡页队伍标签左边 x（宽 85），y 随关卡页在 640~700 之间变


def team_nodes(n):
    """关卡页选中队伍 n 的节点。入口「选队伍」；「选队伍-换k」= 现在选中的是 k，按它的位置平移过去点 n。
    选中的标签是一整块橙色；右边有「克制」按钮才算有标签的关卡页（编队编辑页、演练、家具历险都没有，不会命中）。"""
    def selected(k):
        return {"recognition": {"type": "And", "param": {"box_index": 1, "all_of": [
            {"recognition": {"type": "OCR", "param": {"expected": ["克"], "roi": [560, 630, 100, 90]}}},
            {"recognition": {"type": "ColorMatch", "param": {
                "roi": [TAB_X[k], 630, 85, 90], "lower": [[215, 165, 110]], "upper": [[250, 215, 175]],
                "count": 1200, "connected": True}}}]}}}
    others = [k for k in TAB_X if k != n]
    return {
        "选队伍": {"timeout": 8000, "next": ["选队伍-已选中", *(f"[JumpBack]选队伍-换{k}" for k in others)]},
        "选队伍-已选中": selected(n),
        **{f"选队伍-换{k}": {**selected(k), "action": {"type": "Click", "param": {
            "target": True, "target_offset": [TAB_X[n] - TAB_X[k], 0, 0, 0]}},
            "post_delay": 1500, "focus": f"当前选中的是队伍{k}，切到队伍{n}"} for k in others}}


# ---------------------------------------------------------------- setup

def cmd_setup(args):
    """给了项目目录就重新读 MFA 的 ADB 配置；不给目录只改传了的那几项。box 登记、端口等其他内容保留。"""
    cfg = {"port": DEFAULT_PORT, "adb_path": "", "serial": "", "resource": ""}
    if CFG_FILE.exists():
        cfg.update(load_cfg())
    if not args.project and not cfg.get("project"):
        sys.exit("第一次要给项目目录: maa.py setup <项目目录>")
    proj = Path(args.project or cfg["project"]).resolve()
    if not (proj / "interface.json").exists():
        sys.exit(f"{proj} 下没有 interface.json，不是 MaaFramework 项目")
    moved = cfg.get("project") not in (None, str(proj))
    cfg["project"] = str(proj)
    # 尝试从 MFA 配置里读出 ADB 和资源设置
    mfa = proj / "config" / "config.json"
    if args.project and mfa.exists():
        text = mfa.read_text(encoding="utf-8", errors="ignore")
        for key, name in (("adb_path", "AdbPath"), ("serial", "AdbSerial"), ("resource", "Instance.default.Resource")):
            m = re.search(rf'"{re.escape(name)}"\s*:\s*"([^"]*)"', text)
            if m:
                cfg[key] = m.group(1)
    for k in ("adb_path", "serial", "resource"):
        if getattr(args, k):
            cfg[k] = getattr(args, k)
    HOME.mkdir(parents=True, exist_ok=True)
    for d in ("bundle/pipeline", "bundle/image", "shots"):
        (HOME / d).mkdir(parents=True, exist_ok=True)
    CFG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in cfg.items() if k != "box"}, ensure_ascii=False, indent=2))
    print("daemon 已经在跑的话：" + ("换了项目，跑 stop-daemon，下条命令会用新配置重启" if moved else "改了设备跑 connect，改了资源跑 reload"))


# ---------------------------------------------------------------- client

JSON_HEADER = {"Content-Type": "application/json"}


def request(cfg, cmd, payload=None, timeout=None, autostart=True):
    url = f"http://127.0.0.1:{cfg['port']}/{cmd}"
    data = json.dumps(payload or {}, ensure_ascii=False).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data, headers=JSON_HEADER), timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.URLError as e:
        if not autostart or isinstance(e, urllib.error.HTTPError) or not isinstance(e.reason, ConnectionRefusedError):
            raise
    start_daemon(cfg)
    return request(cfg, cmd, payload, timeout, autostart=False)


def start_daemon(cfg):
    proj = Path(cfg["project"])
    py = proj / "python" / "python.exe"
    py = str(py) if py.exists() else sys.executable
    log = open(HOME / "daemon.log", "w", encoding="utf-8")
    flags = 0x08000000 | 0x00000200 if os.name == "nt" else 0  # CREATE_NO_WINDOW | NEW_PROCESS_GROUP
    proc = subprocess.Popen([py, "-u", os.path.abspath(__file__), "_serve"], cwd=str(proj),
                            stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=flags)
    for _ in range(120):
        time.sleep(0.5)
        if proc.poll() is not None:
            break
        try:
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{cfg['port']}/ping", b"{}", headers=JSON_HEADER), timeout=2)
            return
        except Exception:
            pass
    sys.exit(f"daemon 启动失败，见 {HOME / 'daemon.log'}")


def show(res):
    if not res.get("ok", True):
        print("ERROR:", res.get("error"))
        sys.exit(1)
    out = res.get("out")
    print(out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, indent=1))


def parse_roi(s):
    return [int(v) for v in re.split(r"[ ,]+", s.strip())] if s else None


def parse_set(items):
    """--set 节点.字段=值 -> override。不用写引号，PowerShell 也能原样传进来。next / on_error 用逗号分隔多个节点。"""
    ov = {}
    for it in items:
        left, eq, val = it.partition("=")
        node, dot, field = left.rpartition(".")
        if not (eq and dot and node and field):
            raise ValueError(f"--set 要写成 节点.字段=值，收到 {it!r}")
        if field in ("next", "on_error"):
            val = [v for v in re.split(r"[,，]", val) if v]
        elif field not in ("expected", "template"):  # 这两个总是文字，expected=12 别变成数字
            try:
                val = json.loads(val)
            except ValueError:
                pass
        ov.setdefault(node, {})[field] = val
    return ov


def client_main(args):
    cfg = load_cfg()
    c = args.cmd
    p = {k: v for k, v in vars(args).items() if k not in ("cmd", "func") and v is not None}
    if "roi" in p:
        p["roi"] = parse_roi(p["roi"])
    if c == "run" and p.get("override"):
        o = p["override"]
        try:
            p["override"] = json.loads(Path(o).read_text(encoding="utf-8") if os.path.exists(o) else o)
        except ValueError as e:
            sys.exit(f"--override 不是合法 JSON（{e}），收到: {o[:200]}\n"
                     "PowerShell 会吃掉里面的双引号：改用 --set 节点.字段=值，或把 JSON 存成文件传路径")
    if c == "run" and p.get("pipeline"):
        p["override"] = deep_merge(json.loads(Path(p.pop("pipeline")).read_text(encoding="utf-8")), p.get("override", {}))
    if c == "run" and p.get("set"):
        try:
            ov = parse_set(p.pop("set"))
        except ValueError as e:
            sys.exit(str(e))
        p["set_nodes"] = [n for n in ov if n not in p.get("override", {})]  # daemon 核对名字，写错了不会悄悄没生效
        p["override"] = deep_merge(p.get("override", {}), ov)
    if c == "shot" and p.get("out"):  # daemon 的当前目录是 MaaYuan，相对路径要先换算
        p["out"] = os.path.abspath(p["out"])
    if c == "stop-daemon":
        try:
            request(cfg, "quit", autostart=False, timeout=5)
        except Exception:
            print("daemon 未运行")
            return
        for _ in range(20):  # 等旧进程真正退出，避免下一条命令连到它
            time.sleep(0.25)
            try:
                urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{cfg['port']}/ping", b"{}", headers=JSON_HEADER), timeout=1)
            except Exception:
                break
        print("daemon 已关闭")
        return
    show(request(cfg, c, p))
    if c == "status":
        print("\n".join(filter(None, [hub_summary(), box_summary(cfg)])))


LOG_RE = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\.\d+\].*?\[msg=([\w.]+)\] \[details=(.*)\]\s*$")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def fold_loops(seq, max_period=4, min_rep=3):
    """[a,b,a,b,a,b,c] -> [([a,b],3),([c],1)]：把连续重复的节点环折叠起来。"""
    out, i = [], 0
    while i < len(seq):
        best = (1, 1)
        for p in range(1, max_period + 1):
            rep = 1
            while seq[i + rep * p:i + (rep + 1) * p] == seq[i:i + p]:
                rep += 1
            if rep >= min_rep and rep * p > best[0] * best[1]:
                best = (p, rep)
        p, rep = best
        out.append((seq[i:i + p], rep))
        i += p * rep
    return out


def cmd_log(args):
    """从 maa.log / agent.log 提炼最近一次任务：命中节点（含 focus 说明）、循环、卡在哪、agent 报错。"""
    path = HOME / "log" / "maa.log"
    if not path.exists():
        sys.exit(f"没有日志: {path}")
    lines = []
    for p in (path.with_name("maa.bak.log"), path):  # maa.log 满了会轮转成 maa.bak.log，任务可能被切成两半
        if p.exists():
            try:
                with open(p, "rb") as f:
                    f.seek(max(0, p.stat().st_size - 8_000_000))
                    lines += f.read().decode("utf-8", "ignore").splitlines()
            except OSError:  # daemon 正在轮转这份日志时会被占用，读不了就跳过
                pass
    evs = []
    for ln in lines:
        m = LOG_RE.match(ln)
        if m and m.group(2).startswith(("Tasker.Task.", "Node.PipelineNode.", "Node.NextList.Failed", "Node.Recognition.Failed")):
            try:
                evs.append((m.group(1), m.group(2), json.loads(m.group(3))))
            except ValueError:
                pass
    # 最近一次真实任务（ocr/find 等命令产生的 recognition/... 任务、stop 产生的 MaaTasker... 任务不算）
    start = next((i for i in range(len(evs) - 1, -1, -1) if evs[i][1] == "Tasker.Task.Starting"
                  and "/" not in evs[i][2].get("entry", "") and not evs[i][2].get("entry", "").startswith("MaaTasker")), None)
    if start is None:
        sys.exit("日志里没找到任务")
    t0, _, d0 = evs[start]
    tid = d0["task_id"]
    evs = [e for e in evs[start:] if e[2].get("task_id") == tid]
    hits, waits, seen, end, last_t = [], {}, {}, None, t0
    for t, msg, d in evs:
        if msg == "Node.Recognition.Failed":  # 记下每个节点最后一次没识别到时看到的东西
            det = (d.get("reco_details") or {}).get("detail") or {}
            items = det.get("all") if isinstance(det, dict) else None
            seen[d["name"]] = [x.get("text") or x.get("count") or x.get("score") for x in items or []][:6]
        elif msg == "Node.PipelineNode.Starting":
            hits.append((t, d["name"], d.get("focus")))
            waits = {}
        elif msg == "Node.PipelineNode.Failed":
            hits.append((t, d["name"] + "(失败)", None))
        elif msg == "Node.NextList.Failed":
            waits.setdefault(d["name"], [t, 0, [x["name"] for x in d.get("list", [])]])[1] += 1
        elif msg in ("Tasker.Task.Succeeded", "Tasker.Task.Failed"):
            end = (t, "成功" if msg.endswith("Succeeded") else "失败")
        last_t = t
    print(f"任务 {d0['entry']}  开始 {t0[11:]}  " + (f"结束 {end[0][11:]} {end[1]}" if end else f"未结束（最后日志 {last_t[11:]}）"))
    names = [h[1] for h in hits]
    folded, i = fold_loops(names), 0
    rows = []
    for grp, rep in folded:
        t, _, focus = hits[i]
        if rep > 1:
            rows.append(f"  {t[11:]}  [{' -> '.join(grp)}] ×{rep}  ⟲循环")
        else:
            rows.append(f"  {t[11:]}  {grp[0]}" + (f"  「{focus}」" if focus else ""))
        i += len(grp) * rep
    if len(rows) > args.n:
        print(f"  …省略前 {len(rows) - args.n} 段")
    print("\n".join(rows[-args.n:]) or "  （没有命中任何节点：入口未识别到）")
    if waits and not end:
        for node, (t, cnt, lst) in waits.items():
            print(f"正在等待: {node} 的 next 都没识别到（自 {t[11:]} 起 {cnt} 轮）")
            for n in lst:
                print(f"  - {n}" + (f"  最后看到: {seen[n]}" if n in seen else ""))
    if folded and folded[-1][1] >= 5 and not end:
        print(f"⚠ 疑似卡死：最后在 {folded[-1][0]} 之间循环了 {folded[-1][1]} 次，建议 stop 后看画面")
    since = time.mktime(time.strptime(t0, "%Y-%m-%d %H:%M:%S"))  # 失败节点的截图，文件名 节点名_时间.png
    shots = sorted((p for p in (HOME / "log" / "on_error").glob("*.png") if p.stat().st_mtime >= since), key=lambda p: p.stat().st_mtime)
    if shots:
        print(f"出错截图（本次任务 {len(shots)} 张）:")
        print("\n".join(f"  {p}" for p in shots[-3:]))
    agent = HOME / "agent.log"
    if agent.exists():
        job = HOME / "job.json"
        off = json.loads(job.read_text()).get("agent_offset", 0) if job.exists() else 0
        with open(agent, "rb") as f:
            f.seek(off if off <= agent.stat().st_size else 0)
            bad = [ANSI_RE.sub("", ln) for ln in f.read().decode("utf-8", "ignore").splitlines()]
        # 自动编队/命盘检查的进度和缺人缺命盘是 info 级，也要看
        bad = [ln for ln in bad if re.search(r"error|warn|Traceback|Exception|编队第|编队完成|未找到|未配置", ln, re.I)
               or ln.startswith(("  File", "    "))]
        if bad:
            print("agent 报错/警告/编队进度（本次任务）:")
            print("\n".join("  " + ln for ln in bad[-args.agent:]))


class Progress:
    """watch 的卡死判定。长任务本来就会在几个节点里转圈（连打、走格子、观星连点），只看「没进新节点」会误报，所以分三档：
    - 一个节点都没进：stall 秒就报；
    - 在最近 20 个节点里转圈：2 倍 stall 才报（观星连点 30 次要 56 秒，过后自己会往下走）；
    - 转圈但点的位置一直在变（走格子），或一圈很慢（>=15 秒，每圈都在打一场）：10 倍 stall，那时也该看一眼了。"""
    SLOW, GRID = 15, 60

    def __init__(self, stall, now):
        self.stall, self.node_t = stall, now
        self.reset(now)

    def reset(self, now):
        self.new_t = self.spot_t = now
        self.recent, self.spots, self.loop = collections.deque(maxlen=20), collections.deque(maxlen=20), []
        self.node_t = max(self.node_t, now)

    def node(self, name, now):
        self.node_t = now
        if name in self.recent:
            self.loop.append(name)
        else:
            self.new_t, self.loop = now, []
        self.recent.append(name)

    def action(self, name, box, now):
        spot = (name, *(v // self.GRID for v in (box[0] + box[2] // 2, box[1] + box[3] // 2)))
        if spot not in self.spots:
            self.spot_t = now
        self.spots.append(spot)

    def stuck(self, now):
        """卡住了返回原因，否则 None。"""
        if now - self.node_t > self.stall:
            return f"⚠ 已 {int(now - self.node_t)}s 没有进入新节点，疑似卡住（最后: {self.recent[-1] if self.recent else '无'}）"
        if not self.loop:
            return None
        secs = now - self.new_t
        lap = secs / max(collections.Counter(self.loop).values())
        busy = now - self.spot_t <= self.stall or lap >= self.SLOW
        if secs <= self.stall * (10 if busy else 2):
            return None
        where = f"已 {int(secs)}s 在 {' / '.join(list(dict.fromkeys(self.loop))[:4])} 之间循环（{len(self.loop)} 次，约 {lap:.0f}s 一圈）"
        return f"{where}，每圈有动静，可能是正常连打，看一眼进度" if busy else f"⚠ {where}，疑似卡死"


def cmd_watch(args):
    """后台任务看门狗：任务结束、命中关键节点（胜利/重开）、或卡住（见 Progress），就打印摘要退出。配合后台运行，退出即通知 agent。"""
    cfg = load_cfg()
    path, agent = HOME / "log" / "maa.log", HOME / "agent.log"
    off = path.stat().st_size if path.exists() else 0
    aoff = agent.stat().st_size if agent.exists() else 0
    on = re.compile(args.on) if args.on else None
    deadline, reason, lost, st = time.monotonic() + args.timeout, None, 0, ""
    prog = Progress(args.stall, time.monotonic())

    def tail(p, o):
        """读 o 之后的完整行（没写完的半行留到下次），返回 (新偏移, 文本)"""
        if not p.exists():
            return o, ""
        if p.stat().st_size < o:  # 轮转了
            o = 0
        with open(p, "rb") as f:
            f.seek(o)
            chunk = f.read()
        chunk = chunk[:chunk.rfind(b"\n") + 1]
        return o + len(chunk), chunk.decode("utf-8", "ignore")

    while not reason:
        time.sleep(3)
        aoff, atext = tail(agent, aoff)
        if re.search(r"编队第|命盘", atext):  # 自动编队每人都走同一圈筛选节点，agent 里的进度才算数
            prog.reset(time.monotonic())
        off, text = tail(path, off)
        if text:
            for ln in text.splitlines():
                m = LOG_RE.match(ln)
                if not m or m.group(2) not in ("Node.PipelineNode.Starting", "Node.Action.Succeeded"):
                    continue
                try:
                    d = json.loads(m.group(3))
                except ValueError:
                    continue
                if m.group(2) == "Node.Action.Succeeded":
                    prog.action(d.get("name"), (d.get("action_details") or {}).get("box") or (0, 0, 0, 0), time.monotonic())
                    continue
                prog.node(d.get("name"), time.monotonic())
                if on and on.search(d.get("name", "")):
                    reason = f"命中 {d['name']}（{m.group(1)[11:]}）"
                    break
        try:
            st, lost = request(cfg, "status", autostart=False, timeout=10).get("out", ""), 0
        except OSError as e:
            lost += 1
            if lost < 3:  # daemon 忙时会超时一次，过会儿就好
                continue
            print(f"⚠ daemon 连不上了（{e}），看 {HOME / 'daemon.log'}")
            return
        if not reason and "运行中" not in st:
            reason = "任务已结束"
        elif not reason and (reason := prog.stuck(time.monotonic())):
            pass
        elif not reason and time.monotonic() > deadline:
            reason = "watch 超时"
    print(reason)
    print(st)
    cmd_log(argparse.Namespace(n=args.n, agent=6))


NOTES_FILE = HOME / "notes.md"
NOTE_KINDS = ("账号", "配方", "坑", "偏好")
UNTIL_RE = re.compile(r"【至 (\d{4}-\d{2}-\d{2})(\??)】")  # 有效期：过了这天自动删；带 ? = 估的日期，到期只提醒去确认
LIMITED_RE = re.compile(r"洞窟|白鹄|地宫|角之分野|家具|历险|重楼|肉鸽|[本下上这]期|[本下]月|截止|活动")  # 像限时内容的，记的时候必须写有效期
NOTES_HEAD = """# 使用沉淀（maa.py note 追加；过时的条目直接编辑本文件删改）
# 账号：练度/命盘短板/标签名/进度   配方：跑通的命令和参数、可用作业 id
# 坑：踩过的问题和绕法               偏好：用户的习惯和要求
# 【至 日期】= 有效期，过期后 notes / note 命令会自动删掉；日期后带 ? 的是估的，到期只提醒确认
"""


def drop_notes(match):
    """删掉 match(行) 为真的条目，返回删掉的行（调用方整行打印出来，删错了还能从输出里找回）。"""
    if not NOTES_FILE.exists():
        return []
    lines = NOTES_FILE.read_text(encoding="utf-8").split("\n")
    gone = [ln for ln in lines if ln.startswith("- ") and match(ln)]
    if gone:
        with open(NOTES_FILE, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(ln for ln in lines if ln not in gone))
    return gone


def expire_notes():
    """过了有效期的条目自动删掉；日期是估的（带 ?）只列出来，让人确认后改日期或删。"""
    today = time.strftime("%Y-%m-%d")

    def due(ln, guess):
        m = UNTIL_RE.search(ln)
        return bool(m) and m.group(1) < today and bool(m.group(2)) == guess
    gone = drop_notes(lambda ln: due(ln, False))
    if gone:
        print(f"已删掉 {len(gone)} 条过期的：")
        print("\n".join(f"  {ln}" for ln in gone))
    unsure = [ln for ln in NOTES_FILE.read_text(encoding="utf-8").split("\n") if due(ln, True)] if NOTES_FILE.exists() else []
    if unsure:
        print(f"⚠ {len(unsure)} 条的有效期是估的，已经到了。去游戏里看活动还在不在：还在就改日期，不在就直接删：")
        print("\n".join(f"  {ln[:70]}…" for ln in unsure))


def cmd_notes(args):
    """开工前查：打印沉淀的经验，可按关键词过滤（标题行和匹配条目）。过期的先自动删掉。"""
    if not NOTES_FILE.exists():
        print(f"（还没有沉淀，文件会建在 {NOTES_FILE}）")
        return
    expire_notes()
    lines = NOTES_FILE.read_text(encoding="utf-8").splitlines()
    if args.keyword:
        rx = re.compile(args.keyword, re.I)
        lines = [ln for ln in lines if ln.startswith("## ") or rx.search(ln)]
        lines = [ln for i, ln in enumerate(lines) if not (ln.startswith("## ") and (i + 1 == len(lines) or lines[i + 1].startswith("## ")))]
    print(f"# {NOTES_FILE}")
    print("\n".join(ln for ln in lines if not ln.startswith("# ")) or "（无匹配）")


def cmd_note(args):
    """收尾时记：按分类追加一条带日期的经验。"""
    if args.kind not in NOTE_KINDS:
        sys.exit(f"分类只能是 {'/'.join(NOTE_KINDS)}")
    tag = ""
    if args.until and args.until != "长期":
        m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})(\??)", args.until)
        try:
            time.strptime(m.group(1), "%Y-%m-%d")
        except (AttributeError, ValueError):
            sys.exit("--until 写 2027-01-01、2027-01-01?（估的日期）或 长期")
        tag = f"【至 {args.until}】"
    hit = LIMITED_RE.search(args.text)
    if hit and not args.until and not UNTIL_RE.search(args.text):
        sys.exit(f"没记：内容里有「{hit.group()}」，像限时的。加 --until 活动结束日期（看游戏活动页或活动日历；查不到就估一个，写成 2027-01-01?），"
                 "确实不会过期的加 --until 长期")
    expire_notes()
    if args.replace:
        acc = re.search(r"【(?!至 )[^】]+】", args.text)
        if not acc:
            sys.exit("--replace 只删同一个账号的旧条目，内容开头要写【账号】")
        rx = re.compile(args.replace, re.I)
        gone = drop_notes(lambda ln: acc.group() in ln and rx.search(ln))
        print(f"删掉被取代的旧条目 {len(gone)} 条" + "".join(f"\n  {ln}" for ln in gone))
    text = NOTES_FILE.read_text(encoding="utf-8") if NOTES_FILE.exists() else NOTES_HEAD + "".join(f"\n## {k}\n" for k in NOTE_KINDS)
    # 内容自带日期开头时去掉，避免「- 日期 日期 …」
    body = re.sub(r"^\d{4}-\d{2}-\d{2}\s*", "", args.text.strip())
    entry = f"- {time.strftime('%Y-%m-%d')} {tag}{body}"
    m = re.search(rf"^## {args.kind}[ \t]*$", text, re.M)
    if not m:  # 手动编辑时把小节删了
        text = text.rstrip("\n") + f"\n\n## {args.kind}\n"
        m = re.search(rf"^## {args.kind}[ \t]*$", text, re.M)
    i = m.end()
    nxt = text.find("\n## ", i)
    end = len(text) if nxt < 0 else nxt
    text = text[:end].rstrip("\n") + "\n" + entry + "\n" + text[end:]
    with open(NOTES_FILE, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    print(f"已记到「{args.kind}」: {entry}")


NODE_DEFAULTS = {"anchor": [], "attach": {}, "enabled": True, "focus": None, "inverse": False, "max_hit": 4294967295,
                 "rate_limit": 1000, "repeat": 1, "repeat_delay": 0, "timeout": 20000, "pre_delay": 200, "post_delay": 200,
                 "on_error": [], "next": []}
PARAM_DEFAULTS = {"contact": 0, "pressure": 1, "target": True, "target_offset": [0, 0, 0, 0], "roi_offset": [0, 0, 0, 0],
                  "index": 0, "model": "", "only_rec": False, "order_by": "Horizontal", "replace": [], "roi": [0, 0, 0, 0],
                  "method": 5, "green_mask": False}


def compact_node(d):
    """去掉默认值，next 列表压成名字，省 token。"""
    out = {}
    for k, v in d.items():
        if k.endswith("_wait_freezes") and isinstance(v, dict) and v.get("time", 0) == 0:
            continue
        if k in NODE_DEFAULTS and v == NODE_DEFAULTS[k]:
            continue
        if k in ("next", "on_error") and isinstance(v, list):
            v = [("[JumpBack]" if n.get("jump_back") else "") + ("[Anchor]" if n.get("anchor") else "") + n["name"]
                 if isinstance(n, dict) else n for n in v]
        if k in ("recognition", "action") and isinstance(v, dict):
            prm = {pk: pv for pk, pv in (v.get("param") or {}).items() if PARAM_DEFAULTS.get(pk, object()) != pv}
            if v.get("type") in ("DirectHit", "DoNothing") and not prm:
                continue
            v = {"type": v.get("type"), **({"param": prm} if prm else {})}
        out[k] = v
    return out


# ---------------------------------------------------------------- daemon

def check_bundle(files, known):
    """bundle 的 pipeline 文件里哪些会让加载失败 -> {文件: 原因}。known = 已加载的节点名。
    next / on_error 指向不存在的节点时，maafw 会让整个 bundle 加载失败；去掉坏文件后它定义的节点也没了，所以反复查到不变。"""
    docs, bad = {}, {}
    for f in files:
        try:
            docs[f] = json.loads(Path(f).read_text(encoding="utf-8-sig"))
        except ValueError as e:
            bad[f] = f"JSON 写错了: {e}"
    while True:
        names = set(known).union(*(docs[f] for f in docs if f not in bad))
        new = {}
        for f, doc in docs.items():
            if f in bad:
                continue
            miss = []
            for node in doc.values():
                for key in ("next", "on_error"):
                    refs = node.get(key, []) if isinstance(node, dict) else []
                    for r in refs if isinstance(refs, list) else [refs]:
                        if isinstance(r, dict):
                            name, anchor = r.get("name", ""), r.get("anchor")
                        else:
                            name, anchor = re.sub(r"^(\[\w+\])+", "", r), "[Anchor]" in r
                        if not anchor and name not in names:
                            miss.append(name)
            if miss:
                new[f] = "引用的节点不存在: " + " ".join(dict.fromkeys(miss))
        if not new:
            return bad
        bad.update(new)


class Daemon:
    def __init__(self, cfg):
        from maa.resource import Resource
        from maa.tasker import Tasker

        self.cfg = cfg
        self.proj = Path(cfg["project"])
        self.iface = json.loads((self.proj / "interface.json").read_text(encoding="utf-8"))
        Tasker.set_log_dir(str(HOME / "log"))
        Tasker.set_save_draw(False)
        Tasker.set_save_on_error(True)  # 节点失败/超时时截图存到 log/on_error/，log 命令会给出路径
        for p in sorted((HOME / "log" / "on_error").glob("*"), key=lambda p: p.stat().st_mtime)[:-30]:
            p.unlink(missing_ok=True)
        self.resource = Resource()
        self.skipped = {}  # 没加载的 fix -> 原因
        self.load_resource()
        self.agent = self.agent_proc = self.agent_log = None
        self.start_agent()
        self.controller = self.serial = None
        self.tasker = Tasker()
        self.job = None
        self.job_info = {}

    # -- 初始化
    def res_paths(self, raw=False):
        res = self.iface.get("resource", [])
        sel = next((r for r in res if r["name"] == self.cfg.get("resource")), res[0] if res else None)
        paths = [(self.proj / p.replace("{PROJECT_DIR}", str(self.proj))).resolve() for p in (sel or {}).get("path", [])]
        bundles = [b.resolve() for b in (SKILL_BUNDLE, HOME / "bundle")]
        if raw:  # 官方原版：用户可能把 skill bundle 加进了 MaaYuan 自己的资源路径（让界面也用 fix），一起剔掉
            return [p for p in paths if p not in bundles]
        # 后加载的覆盖先加载的：项目资源 < skill 自带的通用修复 < 本机 bundle
        for b in bundles:
            if (any((b / "pipeline").glob("*.json")) or any((b / "image").glob("*"))) and b not in paths:
                paths.append(b)
        return paths

    def load_resource(self, res=None, raw=False):
        """项目资源加载失败就报错；skill / 本机 bundle 里有坏文件（多半是 MaaYuan 更新删了节点）就跳过坏的，保证 daemon 能起来。"""
        res = res or self.resource
        bundles = [b.resolve() for b in (SKILL_BUNDLE, HOME / "bundle")]
        todo = [(p, p) for p in self.res_paths(raw)]  # (原目录, 实际加载的目录)
        skipped, i = {}, 0
        res.clear()
        while i < len(todo):
            src, p = todo[i]
            known = res.node_list
            if res.post_bundle(str(p)).wait().succeeded:
                i += 1
                continue
            if src not in bundles:
                raise RuntimeError(f"资源加载失败: {p}")
            bad = check_bundle(sorted((src / "pipeline").rglob("*.json")), known) if p == src else {}
            if bad:
                skipped.update({f.name: why for f, why in bad.items()})
                p = HOME / "bundle-pruned" / str(i)
                shutil.rmtree(p, ignore_errors=True)
                shutil.copytree(src, p, ignore=lambda d, names: [n for n in names if Path(d) / n in bad])
                if not any((p / "pipeline").rglob("*.json")):  # 空的 pipeline 目录也会加载失败
                    shutil.rmtree(p / "pipeline")
                if any(f.is_file() for f in p.rglob("*")):
                    todo[i] = (src, p)
                else:
                    del todo[i]
            else:  # 查不出是哪个文件，或去掉坏的还是不行
                skipped[str(src)] = "整个目录都没加载，原因搜 log/maa.log 里的 ERR"
                del todo[i]
            res.clear()  # 失败过的 resource 不能接着用，从头来
            i = 0
        if not raw:
            self.skipped = skipped
        return res

    def skipped_text(self):
        return "".join(f"\n⚠ 没加载 {f}：{why}" for f, why in self.skipped.items())

    def start_agent(self):
        a = self.iface.get("agent")
        if not a:
            return
        from maa.agent_client import AgentClient
        self.agent = AgentClient()
        self.agent.bind(self.resource)
        sub = lambda s: s.replace("{PROJECT_DIR}", str(self.proj))
        cmd = [sub(a["child_exec"])] + [sub(x) for x in a.get("child_args", [])] + [self.agent.identifier]
        if self.agent_log:
            self.agent_log.close()
        self.agent_log = open(HOME / "agent.log", "w", encoding="utf-8")
        self.agent_proc = subprocess.Popen(cmd, cwd=str(self.proj), stdout=self.agent_log, stderr=subprocess.STDOUT,
                                           creationflags=0x08000000 if os.name == "nt" else 0)
        if not self.agent.connect():
            raise RuntimeError(f"agent 连接失败，见 {HOME / 'agent.log'}")

    def ensure_controller(self):
        if self.controller and self.controller.connected:
            return
        from maa.controller import AdbController
        from maa.toolkit import Toolkit
        adb, serial = self.cfg.get("adb_path"), self.cfg.get("serial")
        found = Toolkit.find_adb_devices()
        tries = [d for d in found if not serial or d.address == serial] or [None]
        # MuMu 端口冲突时会换端口启动（16384→16386），配置的连不上就退到自动发现的模拟器。
        # 只在别的模拟器恰好一台时退：多开时随手连上另一台会去操作别的号
        others = [d for d in found if d not in tries]
        if serial and len(others) == 1:
            tries += others
        ctrl = None
        for d in tries:
            a, s = (adb or str(d.adb_path), d.address) if d else (adb, serial)
            if not a or not s:
                continue
            kw = dict(screencap_methods=d.screencap_methods, input_methods=d.input_methods, config=d.config) if d else {}
            c = AdbController(a, s, **kw)
            if c.post_connection().wait().succeeded:
                ctrl, self.serial = c, s
                break
        if not ctrl:
            if len(others) > 1:
                raise RuntimeError(f"ADB 连接失败: {adb} {serial}；发现多台模拟器 {', '.join(d.address for d in others)}，"
                                   "不知道连哪台，用 setup --serial 指定")
            raise RuntimeError(f"ADB 连接失败: {adb} {serial}" + (f"（自动发现的 {', '.join(d.address for d in found)} 也连不上）" if found else
                               "：确认模拟器已启动，或用 setup --serial 指定"))
        if serial and self.serial != serial:
            print(f"配置的 {serial} 连不上，已改连唯一发现的 {self.serial}（setup --serial {self.serial} 可更新配置）", flush=True)
        self.controller = ctrl
        if not self.tasker.bind(self.resource, ctrl):
            raise RuntimeError("tasker 绑定失败")

    # -- 工具
    def screencap(self):
        self.ensure_controller()
        self.controller.post_screencap().wait()
        return self.controller.cached_image

    def running(self):
        return bool(self.job_info) and not self.job_info["done"]

    def recognize(self, rtype, param, img=None):
        from maa.pipeline import JRecognitionType
        if self.running():  # 识别和任务排同一个队，会一直等到任务结束
            raise RuntimeError(f"有任务在跑，识别要等它结束才会返回: {self.job_status()}。看画面用 shot，看进度用 log，要操作先 stop")
        img = self.screencap() if img is None else img
        if not any(param.roi):  # post_recognition 不把 0,0,0,0 当全屏
            param.roi = (0, 0, img.shape[1], img.shape[0])
        detail = self.tasker.post_recognition(JRecognitionType(rtype), param, img).wait().get()
        node = detail.nodes[0] if detail and detail.nodes else None
        return node.recognition if node else None

    def ocr_results(self, text=None, roi=None):
        from maa.pipeline import JOCR
        reco = self.recognize("OCR", JOCR(expected=[text] if text else [], roi=tuple(roi or (0, 0, 0, 0))))
        if not reco:
            return []
        return reco.filtered_results if text else reco.all_results

    def find_results(self, template, roi=None, threshold=None):
        from maa.pipeline import JTemplateMatch
        reco = self.recognize("TemplateMatch", JTemplateMatch(
            template=[template], roi=tuple(roi or (0, 0, 0, 0)), threshold=[float(threshold or 0.7)]))
        return sorted(reco.filtered_results, key=lambda r: -r.score) if reco else []

    def selected_tab(self):
        """关卡页选中的是队伍几，没有队伍标签返回 0。标签和右边的「克制」按钮同高，选中的那个是整块橙色：饱和度约 100，没选中约 30。
        密探演练也有「克制」但没有标签，那一排三格都是 55 左右，所以看的是最高的比第二高的多出多少。"""
        import cv2
        img = self.screencap()
        rs = self.ocr_results("克", [560, 630, 100, 90])
        if not rs:
            return 0
        y = self.center(rs[0].box)[1]
        sat = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)[:, :, 1]
        vals = sorted(((sat[y - 10:y + 10, x + 5:x + 80].mean(), n) for n, x in TAB_X.items()), reverse=True)
        return vals[0][1] if vals[0][0] - vals[1][0] > 35 else 0

    def guard_start(self, x, y):
        """有队伍标签的关卡页上不许直接点「开始战斗」：标签会自己跳回上次开打的队伍，点了就用错队。只在点到按钮那一带时才 OCR。"""
        if 200 <= x <= 520 and 1135 <= y <= 1215 and self.ocr_results("开始战斗", [200, 1130, 320, 90]) and self.selected_tab():
            raise ValueError("没点：队伍标签会自己跳，直接点「开始战斗」可能用错队。改用 copilot.py start --tab N（会核对队伍）")

    def badge_nums(self, img, x0=226, y0=152, x1=400):
        """当前目标血条左上方那排状态图标各自的层数，从左到右；没有数字的是 None。
        整段 OCR 会把图标和数字粘成「G45」，所以先切开：图标格宽 18、间隔 9，数字紧贴图标右边、离下一个图标 7，再逐个放大认。"""
        import cv2
        import numpy as np
        from maa.pipeline import JOCR
        band = img[y0:y0 + 26]
        low = band.min(axis=2)
        low = np.where(band.max(axis=2).astype(int) - low > 60, 0, low).astype(np.uint8)  # 字和图标是白的；背后的灯笼、红光虽亮但有颜色
        ink = lambda a, b: (low[:, a:b] > 140).sum(axis=0)
        nums, x = [], x0
        while x + 18 < x1 and ink(x, x + 18).sum() >= 8:  # 空的就到头了；彩色图标（黄剑）只有几个白点
            if ink(x, x + 18).sum() > 300:  # 图标最多 180 左右，再多就是背后一片白，别瞎猜
                nums.append("背景太亮")
                break
            end = blank = 0
            for i, n in enumerate(ink(x + 18, x1)):
                blank = 0 if n else blank + 1
                if n:
                    end = i + 1
                if blank >= 5:
                    break
            if not end:
                nums.append(None)
                x += 27
                continue
            # 只留字的亮部、转成白底黑字：直接认原图时，底下的红光和场景会让它时好时坏
            crop = cv2.resize(low[:, x + 18:x + 18 + end + 1], None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
            crop = 255 - np.clip((crop.astype(int) - 90) * 2, 0, 255).astype(np.uint8)
            crop = cv2.cvtColor(cv2.copyMakeBorder(crop, 12, 12, 24, 24, cv2.BORDER_CONSTANT, value=255), cv2.COLOR_GRAY2BGR)
            reco = self.recognize("OCR", JOCR(only_rec=True, roi=(0, 0, crop.shape[1], crop.shape[0])), np.ascontiguousarray(crop))
            text = reco.all_results[0].text if reco and reco.all_results else ""
            nums.append(re.sub(r"\D", "", text.translate(str.maketrans("OoIlZSB", "0011258"))) or "?")
            x += 18 + end + 7
        return nums

    @classmethod
    def fmt(cls, r):
        # 先给中心点，模型直接拿去 click；框留着写 roi 用
        b = r.box
        x, y = cls.center(b)
        return f"{getattr(r, 'text', '')}  点{x},{y}  框{b[0]},{b[1]},{b[2]},{b[3]}  {r.score:.2f}".strip()

    @staticmethod
    def draw_grid(img, ox, oy, sc, step):
        """在截图上画设备坐标网格（已算上 roi 偏移和缩放），看图直接读数"""
        import cv2
        h, w = img.shape[:2]
        xs = range(-(-ox // step) * step, ox + int(w / sc) + 1, step)
        ys = range(-(-oy // step) * step, oy + int(h / sc) + 1, step)
        over = img.copy()
        for X in xs:
            cv2.line(over, (round((X - ox) * sc), 0), (round((X - ox) * sc), h), (0, 255, 255), 1)
        for Y in ys:
            cv2.line(over, (0, round((Y - oy) * sc)), (w, round((Y - oy) * sc)), (0, 255, 255), 1)
        img = cv2.addWeighted(over, 0.5, img, 0.5, 0)
        fs = 0.4 if sc < 0.7 else 0.5
        cw = 10 * fs * 2  # 每个数字的大致像素宽
        # 离右边/顶上太近的标签会被截断或压住 x 标签那一行，不画
        labels = [(str(X), (round((X - ox) * sc) + 2, 12)) for X in xs if round((X - ox) * sc) + 2 + len(str(X)) * cw <= w] \
            + [(str(Y), (2, round((Y - oy) * sc) - 3)) for Y in ys if round((Y - oy) * sc) >= 26]
        for text, pos in labels:
            cv2.putText(img, text, pos, cv2.FONT_HERSHEY_SIMPLEX, fs, (0, 0, 0), 3)
            cv2.putText(img, text, pos, cv2.FONT_HERSHEY_SIMPLEX, fs, (0, 255, 255), 1)
        return img

    @staticmethod
    def center(box):
        return box[0] + box[2] // 2, box[1] + box[3] // 2

    def wait_ctrl(self, job):
        if not job.wait().succeeded:
            raise RuntimeError("操作失败")

    def build_task(self, name, opts, nodes=()):
        t = next((x for x in self.iface["task"] if name in (x["name"], x["entry"])), None)
        if not t and name not in nodes and name not in self.resource.node_list:
            hits = [x for x in self.iface["task"] if not x["name"].startswith("====") and (name in x["name"] or name in x["entry"])]
            if len(hits) == 1:
                t = hits[0]
            elif len(hits) > 1:
                raise ValueError(f"「{name}」匹配到多个任务：{' / '.join(x['name'] for x in hits)}；写全名或 entry")
        if not t:
            return name, {}, 1
        ov, chosen, used = {}, dict(opts), {"_repeat"}
        deep_merge(ov, json.loads(json.dumps(t.get("pipeline_override", {}))))

        def apply(opt_name):
            o = self.iface["option"].get(opt_name)
            if not o:
                return
            used.add(opt_name)
            if o.get("type") == "input":
                used.update(i["name"] for i in o["inputs"])
                vals = {i["name"]: chosen.get(i["name"], chosen.get(opt_name, i.get("default", ""))) for i in o["inputs"]}
                types = {i["name"]: i.get("pipeline_type", "string") for i in o["inputs"]}
                s = json.dumps(o.get("pipeline_override", {}), ensure_ascii=False)
                for k, v in vals.items():
                    if types[k] in ("int", "number"):
                        s = s.replace(f'"{{{k}}}"', str(int(v) if types[k] == "int" else float(v)))
                    s = s.replace(f"{{{k}}}", str(v).replace("\\", "\\\\").replace('"', '\\"'))
                deep_merge(ov, json.loads(s))
                return
            cases = o.get("cases", [])
            names = [c["name"] for c in cases]
            if opt_name in chosen and chosen[opt_name] not in names:
                raise ValueError(f"选项「{opt_name}」没有值「{chosen[opt_name]}」，可选：{' | '.join(names)}")
            want = chosen.get(opt_name, o.get("default_case"))
            case = next((c for c in cases if c["name"] == want), cases[0] if cases else None)
            if case:
                deep_merge(ov, json.loads(json.dumps(case.get("pipeline_override", {}))))
                for sub in case.get("option", []):
                    apply(sub)

        for o in t.get("option", []):
            apply(o)
        if t["entry"] == "抄作业启动位置":
            self.patch_copilot_task(ov, chosen)
        unused = [k for k in chosen if k not in used]
        if unused:
            raise ValueError(f"选项没生效：{', '.join(unused)}（名字不对，或是嵌套选项而父选项没选对应 case；`tasks {name} -v` 看）")
        return t["entry"], ov, int(chosen.get("_repeat", t.get("repeat_count", 1)) if t.get("repeatable") else 1)

    def patch_copilot_task(self, ov, chosen):
        """抄作业V3：每次点「开始战斗」前都核对队伍标签（重开、重进关卡页时游戏会跳回别的标签）；从战斗中接着抄也先切回手动。"""
        m = re.fullmatch(r"队伍([123])", chosen.get("自动选择战斗队伍", ""))
        if m:
            # 官方的检测按固定小框数颜色，标签偏高的关卡页认不到，在编队编辑页会死循环，换成自己的
            ov.update(team_nodes(int(m.group(1))))
            ov["通用-检测所选战斗队伍"] = {"enabled": False}
            nxt = [("[JumpBack]" if n.get("jump_back") else "") + n["name"] if isinstance(n, dict) else n
                   for n in self.resource.get_node_data("抄作业准备开始战斗")["next"]]
            deep_merge(ov, {"抄作业准备开始战斗": {"post_delay": 1500, "next": [
                *(f"[JumpBack]{n}" for n in team_nodes(int(m.group(1))) if n.startswith("选队伍-换")), *nxt]}})
        if chosen.get("战斗中开始抄作业") == "Yes":
            deep_merge(ov, {"抄作业启动位置": {"next": ["[JumpBack]展开战斗面板", "[JumpBack]抄作业切一下手动", "抄作业-战斗开始回合数"]}})

    def summarize(self, detail, last=8):
        if not detail:
            return "任务未执行：pipeline/override 可能不合法（节点名、字段写错），见 log/maa.log"
        nodes = [n for n in detail.nodes if n and n.name]
        tail = " -> ".join(n.name + ("" if n.completed else "(未完成)") for n in nodes[-last:])
        st = "成功" if detail.status.succeeded else "失败" if detail.status.failed else "进行中"
        return f"{st} | 执行 {len(nodes)} 个节点 | 末尾: {tail or '（入口未识别到）'}"

    def _run_job(self, entry, ov, repeat):
        import threading

        def work():
            try:
                for i in range(repeat):
                    self.job_info["round"] = i + 1
                    job = self.tasker.post_task(entry, ov)
                    self.job = job
                    detail = job.wait().get()
                    self.job_info["result"] = self.summarize(detail)
                    if not job.succeeded or self.tasker.stopping:
                        break
            finally:
                self.job_info["done"] = True

        agent_log = HOME / "agent.log"  # 记下起点，log 命令只看本次任务的 agent 输出
        (HOME / "job.json").write_text(json.dumps({"entry": entry, "agent_offset": agent_log.stat().st_size if agent_log.exists() else 0}))
        th = threading.Thread(target=work, daemon=True)
        self.job_info = {"entry": entry, "repeat": repeat, "done": False, "start": time.monotonic(), "thread": th}
        th.start()
        return th

    def job_status(self):
        j = self.job_info
        if not j:
            return "空闲"
        state = "完成" if j["done"] else f"运行中 第{j.get('round', 1)}/{j['repeat']}轮 已{int(time.monotonic() - j['start'])}s"
        return f"[{j['entry']}] {state} | {j.get('result', '')}"

    # -- 命令
    def handle(self, cmd, p):
        if cmd == "ping":
            return "pong"
        if cmd == "status":
            dev = f"{self.serial} {self.controller.resolution} 已连接" if self.controller and self.controller.connected else "未连接"
            return f"项目: {self.proj.name} | 设备: {dev} | agent: {'在线' if self.agent and self.agent.alive else '无'} | 任务: {self.job_status()}" + self.skipped_text()
        if cmd == "connect":
            self.cfg = load_cfg()  # setup 改过设备
            self.controller = None
            self.ensure_controller()
            self.screencap()  # resolution 截过一次图才有值，否则显示 (0, 0)
            cfg_serial = self.cfg.get("serial")
            note = f"（配置的 {cfg_serial} 连不上，setup --serial {self.serial} 可更新配置）" if cfg_serial and cfg_serial != self.serial else ""
            return f"已连接 {self.serial} 分辨率 {self.controller.resolution}{note}"
        if cmd == "shot":
            import cv2
            img = self.screencap()
            out = Path(p.get("out") or HOME / "shots" / "screen.png")
            ox = oy = 0
            if p.get("roi"):
                ox, oy, w, h = p["roi"]
                img = img[oy:oy + h, ox:ox + w]
            sc = float(p.get("scale", 1))
            if sc != 1:
                img = cv2.resize(img, None, fx=sc, fy=sc, interpolation=cv2.INTER_AREA)
            step = int(p["grid"]) if p.get("grid") is not None else (50 if min(img.shape[:2]) / sc < 300 else 100)
            if step:
                img = self.draw_grid(img, ox, oy, sc, step)
                note = f"  黄色网格每 {step}px，标注就是设备坐标，照网格读数直接 click，不用换算"
            elif sc != 1 or ox or oy:
                note = f"  设备坐标 = 图上坐标 ÷ {sc} + ({ox},{oy})"
            else:
                note = ""
            out.parent.mkdir(parents=True, exist_ok=True)
            if not cv2.imwrite(str(out), img, [cv2.IMWRITE_JPEG_QUALITY, 80] if out.suffix.lower() in (".jpg", ".jpeg") else []):
                raise RuntimeError(f"截图没存上: {out}")
            return f"{out}  {img.shape[1]}x{img.shape[0]}{note}"
        if cmd == "bright":  # 每个 roi 的「平均灰度,平均饱和度」（0~255），判断卡牌亮暗/阵亡用
            import cv2
            img = self.screencap()
            gray, sat = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), cv2.cvtColor(img, cv2.COLOR_BGR2HSV)[:, :, 1]
            return " ".join(f"{int(gray[y:y + h, x:x + w].mean())},{int(sat[y:y + h, x:x + w].mean())}"
                            for x, y, w, h in p["rois"])
        if cmd == "tab":
            return str(self.selected_tab())
        if cmd == "badges":
            import cv2
            img = cv2.imread(p["img"]) if p.get("img") else self.screencap()
            return " ".join(n or "-" for n in self.badge_nums(img, *p.get("at", ())))
        if cmd == "crop":
            import cv2
            x, y, w, h = p["roi"]
            name = p["name"] if p["name"].endswith(".png") else p["name"] + ".png"
            out = HOME / "bundle" / "image" / name
            out.parent.mkdir(parents=True, exist_ok=True)
            if not cv2.imwrite(str(out), self.screencap()[y:y + h, x:x + w]):
                raise RuntimeError(f"模板没存上: {out}")
            return f"已保存模板 {name}（reload 后可在 pipeline 里用 \"template\": \"{name}\"）"
        if cmd == "ocr":
            rs = self.ocr_results(p.get("text"), p.get("roi"))
            return "\n".join(self.fmt(r) for r in rs) or "（无文字）"
        if cmd == "find":
            rs = self.find_results(p["template"], p.get("roi"), p.get("threshold"))
            return "\n".join(self.fmt(r) for r in rs) or "（未找到）"
        if cmd == "tap":
            if p["text"].lower().endswith(".png"):  # 模板图：相似度高的优先
                rs = self.find_results(p["text"], p.get("roi"), p.get("threshold"))
            else:  # 文字：短的优先，tap 确定 应点按钮「确定」，而不是正文「是否确定替换」
                rs = sorted(self.ocr_results(p["text"], p.get("roi")), key=lambda r: len(r.text))
            if not rs:
                return f"未找到: {p['text']}"
            r = rs[int(p.get("index", 0))]
            x, y = self.center(r.box)
            if not p.get("force"):
                self.guard_start(x, y)
            self.wait_ctrl(self.controller.post_click(x, y))
            return f"已点击 {self.fmt(r)}"
        if cmd == "click":
            self.ensure_controller()
            self.guard_start(int(p["x"]), int(p["y"]))
            self.wait_ctrl(self.controller.post_click(int(p["x"]), int(p["y"])))
            return "ok"
        if cmd == "swipe":
            self.ensure_controller()
            self.wait_ctrl(self.controller.post_swipe(p["x1"], p["y1"], p["x2"], p["y2"], int(p.get("ms", 300))))
            return "ok"
        if cmd == "key":
            self.ensure_controller()
            if str(p["key"]).lower() in ("home", "3"):  # MuMu 上 maafw 的按键通道把 Home 当返回键（游戏弹「退出确认」），走 adb 才回桌面
                self.handle("shell", {"command": "input keyevent 3"})
                return "ok"
            code = {"back": 4, "enter": 66, "esc": 111}.get(str(p["key"]).lower(), p["key"])
            self.wait_ctrl(self.controller.post_click_key(int(code)))
            return "ok"
        if cmd == "input":
            self.ensure_controller()
            self.wait_ctrl(self.controller.post_input_text(p["text"]))
            return "ok"
        if cmd == "shell":
            self.ensure_controller()
            # maafw 5.6 的 Python 绑定没给这两个函数声明 argtypes，64 位句柄被当 int 传，
            # 句柄地址大时报 OverflowError: int too long to convert（时好时坏）
            import ctypes
            from maa.define import MaaBool, MaaControllerHandle, MaaCtrlId, MaaStringBufferHandle
            from maa.library import Library
            fw = Library.framework()
            fw.MaaControllerPostShell.restype = MaaCtrlId
            fw.MaaControllerPostShell.argtypes = [MaaControllerHandle, ctypes.c_char_p, ctypes.c_int64]
            fw.MaaControllerGetShellOutput.restype = MaaBool
            fw.MaaControllerGetShellOutput.argtypes = [MaaControllerHandle, MaaStringBufferHandle]
            self.controller.post_shell(p["command"]).wait()
            return self.controller.shell_output
        if cmd == "tasks":
            # skill 自己整理的用法和坑，比 MaaYuan 的说明更短更准；MaaYuan 新增任务时这里没有就显示原说明
            tips = json.loads((Path(__file__).parent / "task_tips.json").read_text(encoding="utf-8"))
            lines, f = [], p.get("filter")
            try:
                rx = f and re.compile(f, re.I)
            except re.error:
                rx = re.compile(re.escape(f), re.I)
            for t in self.iface["task"]:
                desc = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", re.sub(r"<[^>]+>", "", t.get("description", "")))
                desc = re.sub(r"\s+", " ", desc).strip()
                tip = tips.get(t["name"], "")
                if rx and not rx.search(t["name"] + t["entry"] + desc + tip):
                    continue
                if t["name"].startswith("===="):
                    lines.append(t["name"])
                    continue
                line = f"{t['name']}  [entry={t['entry']}]"
                if p.get("verbose"):
                    for on in t.get("option", []):
                        o = self.iface["option"].get(on, {})
                        if o.get("type") == "input":
                            line += f"\n   - {on} (input): " + ", ".join(f"{i['name']}={i.get('default', '')}" for i in o["inputs"])
                        else:
                            line += f"\n   - {on}: " + " | ".join(c["name"] for c in o.get("cases", [])) + (f" (默认 {o['default_case']})" if o.get("default_case") else "")
                    if tip:
                        line += "\n   要点: " + tip
                    if desc:
                        line += "\n   说明: " + desc[:300]
                else:
                    if tip and not p.get("filter"):  # 不带关键词是浏览全部，长要点只给第一句
                        first = re.split(r"(?<=[。；])", tip)[0]
                        line += f"  {first}" + ("…（-v 看全）" if len(tip) > len(first) else "")
                    elif tip:
                        line += f"  {tip}"
                    elif desc:
                        first = desc.split("。")[0][:48]
                        line += f"  {first}" + ("…" if len(desc) > len(first) else "")
                    if t.get("option"):
                        line += f"（{len(t['option'])}个选项，-v 看）"
                lines.append(line)
            return "\n".join(lines)
        if cmd == "nodes":
            rx = re.compile(p.get("pattern", ""))
            ns = [n for n in self.resource.node_list if rx.search(n)]
            return f"{len(ns)} 个\n" + "\n".join(ns[:int(p.get("limit", 60))])
        if cmd == "customs":
            if not self.agent:
                return "项目没有 agent"
            return "Custom 识别: " + ", ".join(self.agent.custom_recognition_list) + "\nCustom 动作: " + ", ".join(self.agent.custom_action_list)
        if cmd == "node":
            if p.get("raw"):  # 不含 bundle 覆盖的官方版本，核对 fix 能不能删
                from maa.resource import Resource
                data = self.load_resource(Resource(), raw=True).get_node_data(p["name"])
            else:
                data = self.resource.get_node_data(p["name"])
            if not data:
                return f"无节点 {p['name']}"
            return json.dumps(data if p.get("full") else compact_node(data), ensure_ascii=False, separators=(",", ":"))
        if cmd == "run":
            if self.running():
                raise RuntimeError(f"没启动，已有任务在跑: {self.job_status()}（先 stop）")
            opts = dict(kv.split("=", 1) for kv in p.get("opt", []))
            if p.get("repeat"):
                opts["_repeat"] = p["repeat"]
            unknown = [n for n in p.get("set_nodes", []) if n not in self.resource.node_list]
            if unknown:
                raise ValueError(f"--set 的节点不存在: {' '.join(unknown)}（nodes <正则> 查名字）")
            entry, ov, repeat = self.build_task(p["task"], opts, p.get("override", {}))
            deep_merge(ov, p.get("override", {}))
            if p.get("dry"):
                return f"entry={entry} repeat={repeat}\n" + json.dumps(ov, ensure_ascii=False, separators=(",", ":"))
            self.ensure_controller()
            warn = ""
            if entry == "抄作业启动位置" and opts.get("自动选择战斗队伍", "不指定") == "不指定" and opts.get("战斗中开始抄作业") != "Yes":
                warn = "⚠ 没给 --opt 自动选择战斗队伍=队伍N：游戏会把标签跳回上次开打的队伍，可能用错队；stop 后加上再跑\n"
            th = self._run_job(entry, ov, repeat)
            if p.get("bg"):
                return warn + f"已后台启动 {entry}，用 wait/status 查看"
            th.join(float(p.get("timeout", 540)))
            return warn + self.job_status()
        if cmd == "wait":
            th = self.job_info.get("thread")
            if th:
                th.join(float(p.get("timeout", 540)))
            return self.job_status()
        if cmd == "stop":
            self.tasker.post_stop().wait()
            th = self.job_info.get("thread")
            if th:  # 等 work 线程写完 done，紧接着 run 才不会误报「已有任务在跑」
                th.join(5)
            return "已停止"
        if cmd == "reload":
            if self.running():
                raise RuntimeError(f"没重载，有任务在跑，先 stop: {self.job_status()}")
            self.cfg = load_cfg()  # setup 改过资源
            # interface.json 也重读：MaaYuan 更新、hub_token.py patch 都会改它
            self.iface = json.loads((self.proj / "interface.json").read_text(encoding="utf-8"))
            self.load_resource()
            # agent 进程里有跨任务的缓存（如自动编队的作业方案，换了作业后命盘检查还按旧作业判断），一起重启
            if self.agent:
                self.agent.disconnect()
                self.agent_proc.kill()
                self.agent_proc.wait()
                self.start_agent()
            return f"资源已重载，{len(self.resource.node_list)} 个节点；agent 已重启" + self.skipped_text()
        raise ValueError(f"未知命令 {cmd}")


def allowed_request(headers, port):
    """挡住网页跨域发往 127.0.0.1 的请求和 DNS rebinding。"""
    if headers.get("Origin") or headers.get("Sec-Fetch-Site"):
        return False
    if headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
        return False
    ct = (headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    return ct == "application/json"


def serve():
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    cfg = load_cfg()
    d = Daemon(cfg)

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            if not allowed_request(self.headers, cfg["port"]):
                self.send_response(403)
                self.end_headers()
                return
            cmd = self.path.strip("/")
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            try:
                res = {"ok": True, "out": "bye" if cmd == "quit" else d.handle(cmd, body)}
            except Exception as e:
                res = {"ok": False, "error": f"{type(e).__name__}: {e}"}
            data = json.dumps(res, ensure_ascii=False, default=str).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(data)
            self.wfile.flush()
            if cmd == "quit":
                if d.agent_proc:
                    d.agent_proc.terminate()
                threading.Timer(0.3, os._exit, (0,)).start()

        def log_message(self, *a):
            pass

    print("daemon ready", flush=True)
    ThreadingHTTPServer(("127.0.0.1", cfg["port"]), H).serve_forever()


# ---------------------------------------------------------------- box

# 各账号的密探练度 = MaaYuan 百宝箱「采集密探信息」导出的文件；config.json 的 "box" 记每个号登记了哪个文件或不扫
BOX_FORMAT = "myshare-operator-exchange"
BOX_ACTIONS = ("list", "find", "link", "decline", "forget", "show")


def box_entries(path):
    """采集结果 -> {名字: entry}。文件按密探 upsert，同名取最新一条。"""
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    if doc.get("format") != BOX_FORMAT:
        raise ValueError(f"{path} 不是「采集密探信息」的结果")
    out = {}
    for r in doc.get("records", []):
        for e in r.get("entries", []):
            if e.get("name") and e.get("observed_at", "") >= out.get(e["name"], {}).get("observed_at", ""):
                out[e["name"]] = e
    return out


def box_stars(e):
    """化极星数，觉醒算 6；读不出 None。star_level = 6×(星数−1)+点亮节点数+1，31=觉醒，SP 密探直接是星数。"""
    s = e.get("star_level")
    if not isinstance(s, int):
        return None
    if str(e.get("operator_id", "")).lower().endswith("sp") or s == 0:
        return s
    return 6 if s >= 31 else (s - 1) // 6 + 1


def box_star_text(e):
    s, n = e.get("star_level"), box_stars(e)
    if n is None:
        return "星级?"
    if n == 6:
        return "觉醒"
    if str(e.get("operator_id", "")).lower().endswith("sp") or s == 0:
        return f"{n}星"
    return f"{n}星{(s - 1) % 6}节点"


def box_discs(e):
    """-> [(方案名, [命盘名…])]。未解锁的槽也按图鉴填了名字，没有锁定标记。"""
    return [(d.get("name", d.get("id", "")), [x["ot_name"] for x in d.get("discs", []) if x.get("ot_name")])
            for d in e.get("disc_loadouts", [])]


def box_load(account):
    """登记过的账号 -> {名字: entry}；没登记/不扫 -> None。"""
    st = load_cfg().get("box", {}).get(account)
    if not st or not st.get("file"):
        return None
    return box_entries(st["file"])


def box_summary(cfg):
    states = cfg.get("box", {})
    parts = []
    for acc, st in states.items():
        if st.get("file"):
            try:
                ents = box_entries(st["file"])
                last = max((e.get("observed_at", "") for e in ents.values()), default="")[:10]
                parts.append(f"{acc} 已扫 {last}（{len(ents)} 人）")
            except (OSError, ValueError) as e:
                parts.append(f"{acc} 文件读不了（{e}）")
        elif st.get("declined"):
            parts.append(f"{acc} 不扫（{st['declined']} 拒绝，别再问）")
    tail = "其他号第一次挑作业/打 boss 时问一次" if parts else "还没有账号登记，第一次挑作业/打 boss 时问一次"
    return "box: " + " | ".join(parts + [tail])


def hub_summary():
    """YuanHub 是可选的：配过连接码才有这一行，没有就返回空。只列键名，不显示码。"""
    f = HOME / "hub_tokens.json"
    if not f.exists():
        return ""
    try:
        return "YuanHub: 有连接码 " + " ".join(json.loads(f.read_text(encoding="utf-8-sig")))
    except (OSError, ValueError) as e:
        return f"YuanHub: {f} 读不了（{e}）"


def save_box_state(account, state):
    cfg = load_cfg()
    box = cfg.setdefault("box", {})
    if state is None:
        box.pop(account, None)
    else:
        hub = box.get(account, {}).get("hub")  # 对应 hub_tokens.json 里哪个码，重新登记文件时别丢
        box[account] = {**({"hub": hub} if hub else {}), **state}
    CFG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def cmd_box(args):
    """各账号的 box（密探练度）：登记采集文件 / 记下不扫 / 查看。"""
    cfg = load_cfg()
    a, acc = args.action, args.account
    if a == "list":
        print(box_summary(cfg))
        for k, st in cfg.get("box", {}).items():
            print(f"  {k}: {st}")
        return
    if a == "find":
        owners = {str(Path(st["file"])): k for k, st in cfg.get("box", {}).items() if st.get("file")}
        hits = 0
        for f in sorted(Path(cfg["project"]).glob("*.json")):
            try:
                ents = box_entries(f)
            except (OSError, ValueError):
                continue
            hits += 1
            dates = sorted(e.get("observed_at", "")[:10] for e in ents.values())
            span = f"{dates[0]}~{dates[-1]}" if dates else "空"
            sample = " ".join(list(ents)[:6])
            print(f"{f}  {len(ents)} 人  {span}  {sample}…" + (f"  [已登记为 {owners[str(f)]}]" if str(f) in owners else ""))
        if not hits:
            print(f"（{cfg['project']} 下没有采集结果）")
        return
    if not acc:
        sys.exit(f"box {a} 要给账号名（用户对这个号的叫法，如 大号/小号）")
    if a == "link":
        if not args.rest:
            sys.exit("box link <账号> <文件>（文件名相对 MaaYuan 目录也行）")
        f = Path(args.rest[0])
        f = f if f.is_absolute() else Path(cfg["project"]) / f
        ents = box_entries(f)
        save_box_state(acc, {"file": str(f.resolve()), "linked": time.strftime("%Y-%m-%d")})
        print(f"{acc} -> {f.resolve()}（{len(ents)} 人）")
    elif a == "decline":
        save_box_state(acc, {"declined": time.strftime("%Y-%m-%d")})
        print(f"已记下 {acc} 不扫，以后不再问；用户想扫了再 link")
    elif a == "forget":
        save_box_state(acc, None)
        print(f"已删掉 {acc} 的登记")
    elif a == "show":
        ents = box_load(acc)
        if ents is None:
            sys.exit(f"{acc} 没有登记 box 文件（box list 看登记情况）")
        names = args.rest or sorted(ents, key=lambda n: (-(box_stars(ents[n]) or 0), -(ents[n].get("level") or 0)))
        for n in names:
            e = ents.get(n)
            if not e:
                print(f"{n}  没有（box 里没这个密探，或采集时漏了）")
                continue
            cs = e.get("combat_stats", {})
            discs = " | ".join(f"{k}: {' '.join(v) or '-'}" for k, v in box_discs(e))
            print(f"{n}  {e.get('level', '?')}级 修为{e.get('elite', '?')} {box_star_text(e)}  "
                  f"攻{cs.get('observed_attack', '?')} 血{cs.get('observed_hp', '?')}  {discs}  ({e.get('observed_at', '')[:10]})")


# ---------------------------------------------------------------- cli

def main():
    if len(sys.argv) > 1 and sys.argv[1] == "_serve":
        return serve()
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="maa.py", description="MaaFramework 游戏操作桥")
    sp = ap.add_subparsers(dest="cmd", required=True)

    def add(name, help, *argspecs):
        p = sp.add_parser(name, help=help)
        for a, kw in argspecs:
            p.add_argument(*a, **kw)
        return p

    s = add("setup", "绑定 MaaFramework 项目目录（自动读 MFA 的 ADB 配置）", (["project"], {"nargs": "?", "help": "配置过以后可以不给，只改下面几项"}),
            (["--adb-path"], {}), (["--serial"], {}), (["--resource"], {"help": "interface.json 里的资源名"}))
    s.set_defaults(func=cmd_setup)
    roi = (["--roi"], {"help": "x,y,w,h"})
    add("status", "daemon/设备/任务状态")
    add("connect", "重新连接设备")
    add("shot", "截图存文件，默认画设备坐标网格", (["-o", "--out"], {}), (["--scale"], {"type": float}), roi,
        (["--grid"], {"type": int, "help": "网格间距（设备 px），0 不画"}))
    add("crop", "截取区域存为模板图（存到自建 bundle）", (["name"], {}), (["roi"], {"help": "x,y,w,h"}))
    add("ocr", "OCR 全屏或区域，输出 文字 点x,y 框x,y,w,h 置信度", (["text"], {"nargs": "?", "help": "只返回匹配此正则的"}), roi)
    add("find", "模板匹配，输出 点x,y 框x,y,w,h 相似度", (["template"], {}), (["--threshold"], {"type": float}), roi)
    add("tap", "找到文字（OCR）或模板图（.png）并点击中心", (["text"], {"help": "文字正则，或 xxx.png 模板"}),
        (["--index"], {"type": int}), (["--threshold"], {"type": float}), roi)
    add("click", "点击坐标", (["x"], {"type": int}), (["y"], {"type": int}))
    add("swipe", "滑动", (["x1"], {"type": int}), (["y1"], {"type": int}), (["x2"], {"type": int}), (["y2"], {"type": int}), (["--ms"], {"type": int}))
    add("key", "按键：back/home/enter/esc 或 keycode", (["key"], {}))
    add("input", "输入文字", (["text"], {}))
    add("shell", "adb shell 命令", (["command"], {}))
    add("tasks", "列出项目已有任务", (["filter"], {"nargs": "?", "help": "正则过滤（不分大小写）：匹配名字/入口/说明；不带时长要点只显示第一句"}), (["-v", "--verbose"], {"action": "store_true", "default": None}))
    add("nodes", "按正则列出 pipeline 节点名", (["pattern"], {"nargs": "?"}), (["--limit"], {"type": int}))
    add("customs", "列出 agent 提供的 Custom 识别/动作名")
    add("node", "查看节点定义（默认去掉默认值）", (["name"], {}), (["--full"], {"action": "store_true", "default": None}),
        (["--raw"], {"action": "store_true", "default": None, "help": "MaaYuan 原版，不含 skill/本机 bundle 的覆盖"}))
    add("run", "运行任务（任务名/entry/节点名）", (["task"], {}),
        (["--opt"], {"action": "append", "help": "选项=值，可多次；input 类型用 字段名=值"}),
        (["--override"], {"help": "pipeline_override JSON 字符串或文件"}),
        (["--set"], {"action": "append", "metavar": "节点.字段=值", "help": "改一个节点字段，可多次，如 '某节点.next=stop'、'某节点.timeout=60000'；next 多个用逗号分隔"}),
        (["--pipeline"], {"help": "临时 pipeline 文件（节点会加入 override）"}),
        (["--repeat"], {"type": int}), (["--bg"], {"action": "store_true", "default": None}), (["--timeout"], {"type": float}),
        (["--dry"], {"action": "store_true", "default": None, "help": "只打印 entry 和拼好的 override"}))
    add("wait", "等待后台任务", (["--timeout"], {"type": float}))
    add("watch", "后台看门狗：任务结束 / 命中 --on 节点 / --stall 秒没进新节点 时打印摘要退出（配合后台运行用）",
        (["--stall"], {"type": float, "default": 60, "help": "多少秒没进任何节点算卡住；只在几个节点里原地循环的放宽到 2 倍，每圈都有动静的（连打、走格子）10 倍"}),
        (["--on"], {"default": r"战斗胜利-洞窟|抄作业战斗胜利$|点左上角重开", "help": "命中即退出的节点名正则，空串=不看"}),
        (["--timeout"], {"type": float, "default": 3600}), (["-n"], {"type": int, "default": 8})).set_defaults(func=cmd_watch)
    add("stop", "停止当前任务")
    add("log", "提炼最近一次任务的日志：走过的节点、循环、卡在哪、agent 报错", (["-n"], {"type": int, "default": 30, "help": "最多显示几段"}),
        (["--agent"], {"type": int, "default": 12, "help": "agent.log 报错显示几行"})).set_defaults(func=cmd_log)
    add("notes", "查看沉淀的经验（账号/配方/坑/偏好）", (["keyword"], {"nargs": "?", "help": "正则过滤"})).set_defaults(func=cmd_notes)
    add("note", "追加一条经验", (["kind"], {"help": "/".join(NOTE_KINDS)}), (["text"], {}),
        (["--until"], {"help": "有效期：活动结束日期 2027-01-01，过后自动删；估的写 2027-01-01?；不会过期写 长期。限时内容必填"}),
        (["--replace"], {"help": "正则：先把同账号里匹配的旧条目删掉（同一关打出新结果时用，一关只留一条）"})).set_defaults(func=cmd_note)
    add("box", "各账号的密探练度（百宝箱「采集密探信息」的结果）：list / find 找采集文件 / link 账号 文件 / decline 账号 / forget 账号 / show 账号 [名字…]",
        (["action"], {"nargs": "?", "default": "list", "choices": BOX_ACTIONS}), (["account"], {"nargs": "?"}),
        (["rest"], {"nargs": "*"})).set_defaults(func=cmd_box)
    add("reload", "重载资源（改了自建 pipeline/模板后）")
    add("stop-daemon", "关闭 daemon")
    args = ap.parse_args()
    (getattr(args, "func", None) or client_main)(args)


if __name__ == "__main__":
    main()
