"""（可选，不用 YuanHub 就用不到）YuanHub 连接码按游戏号分开：一个 MaaYuan 实例里切多个号跑时，每个号的同步任务带自己的连接码。

MaaYuan 原本把「连接码」做成资源级选项（一个实例一份），MFA 下发任务时它排在任务选项之后，
会盖掉任务里填的 token，所以只能把它挪进任务：
  patch  把「连接码」从资源选项挪到各同步开关的 Yes 下（改 interface.json；MaaYuan 更新会覆盖，更新后重跑）
  set    按 ~/.maa-skill/hub_tokens.json 给 config.json 里每段号的据点任务打开「记录奖励→同步」并填码
  show   列出每个实例每段是哪个号、同步开没开（不显示码）
  box    从 YuanHub 拉练度存成本地 box 并登记（只读）：box 大号=官服（第一次，= 后面是 hub_tokens.json 的键），以后 box 大号；不给名字=全部
  calendar  游戏活动日历：正在进行和 30 天内开始的活动、起止时间（只读）；用 hub_tokens.json 里「日历」开头的键，也可以写明键名
set/patch 之前要先关掉 MaaYuan（它退出时会把内存里的配置写回去）。只用标准库。用法见 references/maayuan.md。
"""
import argparse
import json
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import maa  # noqa: E402

OPEN_API = "https://api.yuanhug.cn/open-api/"
TOKENS = maa.HOME / "hub_tokens.json"  # {"官服": "...", "港服123": "...", "港服456": "..."}
SYNC_TASKS = ("🏯 据点日常", "🏯 派遣四合一", "🏯 据点情报二合一")
HOST_CASES = (("同步到YuanHub", "Yes"), ("同步至YuanHub", "Yes"), ("百宝箱-模式", "星石背包整理"))
DESC = "每个任务填它所在那段游戏号绑定的 YuanHub 连接码（skill 的 hub_token.py patch 把连接码从主界面挪到了任务里）。"


def proj():
    cfg = maa.load_cfg()
    p = Path(cfg.get("project", "")) if cfg else None
    if not p or not (p / "interface.json").exists():
        sys.exit("没配置 MaaYuan 目录，先 maa.py setup")
    return p


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def read_tokens(instead):
    if not TOKENS.exists():
        sys.exit(f"没配 YuanHub 连接码。YuanHub 是可选的，不用的话{instead}。\n"
                 f"要用就建 {TOKENS}，格式：{{\"官服\": \"连接码\", \"港服123\": \"连接码\"}}")
    return load(TOKENS)


def dump(path, data, backup):
    bak = path.with_name(path.name + backup)
    if not bak.exists():
        shutil.copy2(path, bak)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8", newline="\r\n")


def ensure_closed():
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq MaaYuan.exe"], capture_output=True, text=True).stdout
    if "MaaYuan.exe" in out:
        sys.exit("MaaYuan 还开着，先关掉再跑（它退出时会把配置写回去，改动会丢）")


def patch(p):
    path = p / "interface.json"
    iface = load(path)
    changed = []
    for r in iface.get("resource", []):
        if "连接码" in r.get("option", []):
            r["option"].remove("连接码")
            if not r["option"]:
                del r["option"]
            changed.append(f"资源「{r['name']}」去掉连接码")
    for opt, case_name in HOST_CASES:
        case = next(c for c in iface["option"][opt]["cases"] if c["name"] == case_name)
        if "连接码" not in case.setdefault("option", []):
            case["option"].append("连接码")
            changed.append(f"{opt}={case_name} 下加连接码")
    inp = iface["option"]["连接码"]["inputs"][0]
    if inp.get("description") != DESC:
        inp["description"] = DESC
    if changed:
        dump(path, iface, f".bak-{iface.get('version', '')}-原版")  # 带版本号，每次更新后都留一份新的原件
    print("\n".join(changed) or "interface.json 已经改过了")


def segments(items, versions):
    """逐行给出 (任务, 号)。不切号的「启动游戏」沿用同一服上一段的号；没勾的「启动游戏」不算换号。"""
    acc, last = "?", {}
    for t in items:
        if t["name"] == "🚀 启动游戏" and checked(t):
            o = {x["name"]: x for x in t.get("option", [])}
            server = versions[o.get("请选择游戏版本", {}).get("index", 0)].split(" - ")[-1]
            sw = o.get("使用指定账号登录", {})
            prefix = (sw.get("sub_options") or [{}])[0].get("data", {}).get("account", "") if sw.get("index") == 1 else ""
            acc = server + prefix if prefix else last.get(server, server)
            last[server] = acc
        yield t, acc


def checked(t):
    return t.get("check", t.get("default_check"))


def record_opt(t):
    return next((x for x in t.get("option", []) if x["name"] == "记录奖励内容及数量"), None)


def instances(p, only):
    app = load(p / "appsettings.json")
    names = {i: app.get(f"Instance.{i}.Name", i) for i in app.get("Instances.List", "").split(",") if i}
    return {i: n for i, n in names.items() if not only or only in (i, n)}


def show(p, only):
    cfg, iface = load(p / "config" / "config.json"), load(p / "interface.json")
    versions = [c["name"] for c in iface["option"]["请选择游戏版本"]["cases"]]
    tokens = load(TOKENS) if TOKENS.exists() else {}
    for iid, name in instances(p, only).items():
        print(f"== {name}（{iid}）")
        for t, acc in segments(cfg.get(f"Instance.{iid}.TaskItems", []), versions):
            if t["name"] == "🚀 启动游戏" and checked(t):
                print(f"  -- {acc}{'' if acc in tokens else '（hub_tokens.json 里没有这个号）'}")
            elif t["name"] in SYNC_TASKS and checked(t):
                o = record_opt(t)
                sync = o and o.get("index") == 1 and any(s["name"] == "同步到YuanHub" and s.get("index") == 1 for s in o.get("sub_options", []))
                print(f"     {t['name']}  同步：{'开' if sync else '关'}")


def set_tokens(p, only):
    ensure_closed()
    tokens = read_tokens("任务里的「同步到YuanHub」选 No 就行")
    path = p / "config" / "config.json"
    cfg, iface = load(path), load(p / "interface.json")
    if any("连接码" in r.get("option", []) for r in iface.get("resource", [])):
        sys.exit("interface.json 还没 patch（资源级连接码会盖掉任务里的），先跑 patch")
    versions = [c["name"] for c in iface["option"]["请选择游戏版本"]["cases"]]
    done, missing = 0, set()
    for iid, name in instances(p, only).items():
        for t, acc in segments(cfg.get(f"Instance.{iid}.TaskItems", []), versions):
            if t["name"] not in SYNC_TASKS or not checked(t):
                continue
            if acc not in tokens:
                missing.add(f"{name}:{acc}")
                continue
            new = {"name": "记录奖励内容及数量", "index": 1, "sub_options": [
                {"name": "同步到YuanHub", "index": 1, "sub_options": [
                    {"name": "连接码", "index": 0, "data": {"token": tokens[acc]}}]}]}
            opts = t.setdefault("option", [])
            old = record_opt(t)
            if old:
                opts[opts.index(old)] = new
            else:
                opts.insert(0, new)
            done += 1
    dump(path, cfg, ".bak-连接码")
    print(f"填了 {done} 个任务" + (f"；没码跳过：{', '.join(sorted(missing))}" if missing else ""))


def open_api(path, token):
    req = urllib.request.Request(OPEN_API + path, headers={"Authorization": "Bearer " + token, "Accept": "application/json",
                                                           "User-Agent": "MaaYuan-OperatorGrowth/3"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read().decode())["data"]
    except urllib.error.HTTPError as e:
        sys.exit(f"YuanHub 返回 {e.code}: {e.read().decode(errors='replace')[:300].replace(token, '<码>')}")


def last_seen(entries):
    return max((e.get("observed_at", "") for e in entries), default="")[:10]


def pull_box(p, specs):
    tokens = read_tokens("用百宝箱「采集密探信息」扫到本地，再 maa.py box link（见 references/copilot.md 第 1 节）")
    states = maa.load_cfg().get("box", {})
    specs = specs or [a for a, st in states.items() if st.get("hub")]
    if not specs:
        sys.exit("第一次要写明用哪个码：box 大号=官服（= 后面是 hub_tokens.json 的键：" + " ".join(tokens) + "）")
    names = {o["id"]: o["name"] for o in load(p / "agent" / "operators.json")["OPERATORS"]}
    for spec in specs:
        acc, _, key = spec.partition("=")
        old = states.get(acc, {})
        key = key or old.get("hub", "")
        if key not in tokens:
            sys.exit(f"{acc}：hub_tokens.json 里没有「{key}」，写成 {acc}=<键>，键有 {' '.join(tokens)}")
        info, data = open_api("operator/account", tokens[key]), open_api("operator/current", tokens[key])
        entries, unknown = [], []
        for oid, e in ((i, e) for doc in data for i, e in doc["entries"].items()):
            if oid not in names:
                unknown.append(oid)
                continue
            cs = e.get("combat_stats") or {}
            entries.append({"operator_id": oid, "name": names[oid], "observed_at": cs.get("observed_at") or e.get("updated_at") or "",
                            **{k: e.get(k) for k in ("level", "elite", "star_level")}, "combat_stats": cs,
                            "disc_loadouts": e.get("disc_loadouts") or []})
        if not entries:
            sys.exit(f"{acc}：YuanHub 上没有练度，没写文件")
        out = maa.HOME / "box" / f"{acc}.json"
        out.parent.mkdir(exist_ok=True)
        out.write_text(json.dumps({"format": maa.BOX_FORMAT, "source": "yuanhub-current", "account": info["name"], "game": info["game"],
                                   "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "records": [{"entries": entries}]},
                                  ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{acc} <- YuanHub「{info['name']}」({info['game']}) {len(entries)} 人，最近更新 {last_seen(entries)} -> {out}"
              + (f"；operators.json 里没有: {' '.join(unknown)}" if unknown else ""))
        new = {"hub": key, "file": str(out), "linked": time.strftime("%Y-%m-%d")}
        if old.get("file") and Path(old["file"]) != out and Path(old["file"]).exists():
            local = last_seen(maa.box_entries(old["file"]).values())
            if local > last_seen(entries):
                print(f"  现在登记的 {old['file']} 更新（{local}），没换；要换就 maa.py box link {acc} {out}")
                new = {**old, "hub": key}
        maa.save_box_state(acc, new)


def calendar_lines(items, today, soon):
    """没结束、最晚 soon 那天开始的活动，按截止排序。时间都是北京时间，接口没给钟点就只写日期。"""
    at = lambda e, k: " ".join(v for v in (e.get(f"{k}_date"), e.get(f"{k}_time")) if v) or "?"
    live = [e for e in items if (e.get("end_date") or "9999") >= today and (e.get("start_date") or "") <= soon]
    live.sort(key=lambda e: (e.get("end_date") or "9999", e.get("end_time") or ""))
    return [f"  {e['title']}  {at(e, 'start')} ~ {at(e, 'end')}" + ("（未开始）" if (e.get("start_date") or "") > today else "")
            + ("  卡池" if e.get("category") == "RECRUITMENT" else "") for e in live]


def calendar(keys):
    tokens = read_tokens("活动日期看游戏里的活动页")
    keys = keys or [k for k in tokens if k.startswith("日历")]
    if not keys or any(k not in tokens for k in keys):
        sys.exit(f"{TOKENS} 里要有勾了 calendar:read 的码，键名用「日历」开头，或写明键名。现有的键: {' '.join(tokens) or '无'}")
    days = [time.strftime("%Y-%m-%d", time.localtime(time.time() + d * 86400)) for d in (0, 30)]
    for k in keys:
        data = open_api("calendar/events", tokens[k])
        print(f"== {data['game']}（北京时间）")
        print("\n".join(calendar_lines(data["items"], *days)) or "  （没有）")


def main():
    for s in (sys.stdout, sys.stderr):  # 任务名带 emoji，GBK 终端/管道会 UnicodeEncodeError
        s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["patch", "set", "show", "box", "calendar"])
    ap.add_argument("accounts", nargs="*", help="box 用：账号，或 账号=hub_tokens.json 的键；calendar 用：键名")
    ap.add_argument("--instance", help="只处理这个实例（名字或 id）")
    a = ap.parse_args()
    if a.cmd == "calendar":
        return calendar(a.accounts)
    p = proj()
    if a.cmd == "patch":
        ensure_closed()
        patch(p)
    elif a.cmd == "set":
        set_tokens(p, a.instance)
    elif a.cmd == "box":
        pull_box(p, a.accounts)
    else:
        show(p, a.instance)


if __name__ == "__main__":
    main()
