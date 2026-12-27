#!/usr/bin/env python3
"""代号鸢音游自动演奏（建鼓、阮）。只支持 MuMu。用法见 references/rhythm.md。
这里只用标准库：点界面走 maa.py 的 daemon，识别和敲击在 rhythm_core.py，用 MaaYuan 自带的 Python 跑。"""
import argparse
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import maa  # noqa: E402

PLAYABLE = ("建鼓", "阮")                         # 按好打的顺序
START = r"^开始(练习|演奏)$"
DANGER = r"白金币|购买|二级密码"                    # 出现就停，不能顺手点「确认」
OCR_RE = re.compile(r"^(.*?)\s*点(-?\d+),(-?\d+)\s+框")
NOISE = re.compile(r"x: \d|after convert|product: |nemu_connect|connect ")  # MuMu 的 DLL 每次触摸都往终端打几行
REC = maa.HOME / "shots" / "rhythm"
CFG = None


# ---------------------------------------------------------------- 界面

def call(cmd, **p):
    res = maa.request(CFG, cmd, p)
    if not res.get("ok", True):
        raise RuntimeError(f"{cmd} 失败: {res.get('error')}")
    return res.get("out")


def ocr(roi=None):
    """[(文字, x, y)]"""
    out = call("ocr", **({"roi": roi} if roi else {}))
    return [(m.group(1), int(m.group(2)), int(m.group(3))) for m in map(OCR_RE.match, out.splitlines()) if m and m.group(1)]


def click(x, y, wait=0.0):
    call("click", x=x, y=y)
    time.sleep(wait)


def tap(text, wait=0.0):
    if call("tap", text=text).startswith("未找到"):
        raise RuntimeError(f"没找到「{text}」")
    time.sleep(wait)


def texts(rows):
    return " ".join(t for t, _, _ in rows)


def song_page(rows):
    """曲谱页 → {曲名, 按钮, 合奏, 乐器: [自己, 搭档]}；不在曲谱页（或开着乐器面板）返回 None"""
    btn = next((t for t, _, _ in rows if re.match(START, t)), None)
    if not btn or any(t == "确认选择" for t, _, _ in rows):
        return None
    title = next((t for t, x, y in rows if 130 < x < 200 and 300 < y < 500), "?")
    return {"曲名": re.sub(r"[易普難难寶]$", "", title), "按钮": btn, "合奏": any(t.startswith("合奏") for t, _, _ in rows),
            "乐器": [t for t, x, y in sorted(rows, key=lambda r: r[1]) if 985 < y < 1045]}


def need_song_page():
    p = song_page(ocr())
    if not p:
        raise RuntimeError("不在曲谱页（要有「开始演奏/开始练习」）。结算、对话里先跑 back")
    return p


def playable(names, duet):
    """自己的乐器在左边；合奏中途会交换，两个都要会"""
    return bool(names) and all(n in PLAYABLE for n in (names[:2] if duet else names[:1])) and (not duet or len(names) > 1)


def panel_rows(rows):
    """乐器面板 → [([自己, 搭档], y)]。名字被裁掉一半的行读不全，要滚动后再看"""
    left = [(t, y) for t, x, y in rows if 200 < x < 290]
    right = [(t, y) for t, x, y in rows if 420 < x < 500]
    return [([t] + [r for r, ry in right if abs(ry - y) < 15], y) for t, y in left]


def back():
    """从结算、奖励、对话一路点回曲谱页"""
    for _ in range(25):
        rows = ocr()
        p = song_page(rows)
        if p:
            return p
        if re.search(DANGER, texts(rows)):
            raise RuntimeError(f"画面上有要花钱的东西，没有点，先看清楚: {texts(rows)}")
        names = [t for t, _, _ in rows]
        btn = next((b for b in ("确认", "确定") if b in names), None)
        if btn:
            tap(f"^{btn}$", 2)
        else:
            click(360, 1240, 2)
    raise RuntimeError(f"没回到曲谱页: {texts(rows)}")


def pick(want=None):
    """选乐器。want=自己的乐器名；不给就建鼓优先"""
    p = need_song_page()
    click(284, 964, 3)
    found, seen = {}, []
    for i in range(4):                           # 列表最后一行常被裁掉，滚下去再读
        rows = panel_rows(ocr([60, 420, 620, 550]))
        if i == 0 and not rows:
            raise RuntimeError("乐器面板没打开")
        for names, y in rows:
            if names not in seen:
                seen.append(names)
            if playable(names, p["合奏"]):
                found[names[0]] = (names, y)
        now = [n for n in ([want] if want else PLAYABLE[:1]) if n in found]
        if now or i == 3:
            break
        found.clear()                            # 滚动后坐标就变了
        call("swipe", x1=360, y1=850, x2=360, y2=550, ms=600)
        time.sleep(1.5)
    best = next((n for n in ([want] if want else PLAYABLE) if n in found), None)
    if not best:
        click(653, 230)                          # 关面板
        raise RuntimeError(f"没有能打的乐器组合，面板上有: {'、'.join('+'.join(s) for s in seen)}")
    names, y = found[best]
    click(243, y - 82, 1.5)                      # 点图标，点名字没反应
    tap("^确认选择$", 3)
    p = need_song_page()
    if p["乐器"][:1] != names[:1]:
        raise RuntimeError(f"要选 {'+'.join(names)}，现在是 {'+'.join(p['乐器'])}")
    return p


def play(a, rec):
    """在曲谱页开打，打完停在结算页，返回画面文字"""
    p = need_song_page()
    if not playable(p["乐器"], p["合奏"]):
        p = pick()
    print(f"{p['曲名']}（{'合奏' if p['合奏'] else '独奏'}）{'+'.join(p['乐器'][:2])} {p['按钮']}", flush=True)
    tap(p["按钮"])
    core("play", *device(a), "--rec", rec, "--max", a.max, "--idle", a.idle, "--offset", a.offset, "--roffset", a.roffset, "--v", a.v, "--rv", a.rv)
    print((Path(rec) / "last.log").read_text(encoding="utf-8").splitlines()[0])
    time.sleep(5)
    end = texts(ocr())
    print("结算:", end, flush=True)
    return end


def next_song():
    old = back()["曲名"]
    click(665, 455, 4)
    for _ in range(25):                          # 第一次进会有剧情对话
        p = song_page(ocr())
        if p:
            if p["曲名"] == old:
                raise RuntimeError(f"还停在「{old}」：已经是最后一首，或者下一首没解锁")
            return p
        click(360, 940, 1.2)
    raise RuntimeError("没翻到下一首")


# ---------------------------------------------------------------- 调 rhythm_core.py

def mumu(adb):
    """从 adb 路径往上找 MuMu 安装目录 → (目录, dll)"""
    for d in Path(adb).parents:
        dll = [f for pat in ("nx_device/*/shell/sdk", "nx_main/sdk", "shell/sdk") for f in sorted(d.glob(pat + "/external_renderer_ipc.dll"), reverse=True)]
        if dll:
            return d, dll[0]
    raise RuntimeError(f"按 adb 路径 {adb or '（空）'} 找不到 MuMu 的 external_renderer_ipc.dll。只支持 MuMu；"
                       "adb 不是 MuMu 自带的话，用 maa.py setup --adb-path 指到它目录里的 adb.exe")


def mumu_index(serial):
    """MuMu 多开的 adb 端口是 16384 + 32 × 实例号"""
    port = int(m.group(1)) if (m := re.search(r":(\d+)$", serial or "")) else 0
    return (port - 16384) // 32 if port >= 16384 and (port - 16384) % 32 == 0 else 0


def device(a):
    root, dll = mumu(CFG.get("adb_path") or "")
    return ["--root", root, "--dll", dll, "--index", mumu_index(CFG.get("serial")) if a.index is None else a.index, "--display", a.display]


def core(*args):
    py = Path(CFG["project"]) / "python" / "python.exe"
    r = subprocess.run([str(py) if py.exists() else sys.executable, "-X", "utf8", str(Path(__file__).with_name("rhythm_core.py")), *map(str, args)],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
    out = "\n".join(ln for ln in r.stdout.splitlines() if ln.strip() and not NOISE.match(ln))
    if out:
        print(out, flush=True)
    if r.returncode:
        raise RuntimeError("rhythm_core 出错，见上面")


# ---------------------------------------------------------------- 命令

def show(p):
    print(f"{p['曲名']}（{'合奏' if p['合奏'] else '独奏'}）乐器 {'+'.join(p['乐器'])}，{p['按钮']}")


def cmd_go(a):
    play(a, a.rec or REC / "go")


def cmd_all(a):
    for i in range(1, a.count + 1):
        for t in (1, 2):                         # 第一次用某种乐器有新手教程，那遍必废但退还次数
            print(f"== 第 {i} 首 第 {t} 遍", flush=True)
            play(a, Path(a.rec or REC) / f"{i}-{t}")
            time.sleep(20)
            if back()["按钮"] == "开始练习":       # 通关过才变成练习
                break
        else:
            raise RuntimeError("两遍都没通关，停")
        if i < a.count:
            show(next_song())


def main():
    global CFG
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="rhythm.py", description="音游自动演奏（建鼓、阮），只支持 MuMu 720x1280")
    sp = ap.add_subparsers(dest="cmd", required=True)
    dev = argparse.ArgumentParser(add_help=False)
    dev.add_argument("--index", type=int, help="MuMu 实例号，默认按 adb 端口算")
    dev.add_argument("--display", type=int, default=0, help="开了「后台保活」截到黑屏时换 1、2 试")
    speed = argparse.ArgumentParser(add_help=False)
    speed.add_argument("--v", type=float, default=0.421, help="建鼓音符速度 px/ms")
    speed.add_argument("--rv", type=float, default=0.0873, help="阮弧扩散速度 半尺寸px/ms")
    tune = argparse.ArgumentParser(add_help=False)
    tune.add_argument("--max", type=float, default=220, help="最多打多少秒")
    tune.add_argument("--idle", type=float, default=25, help="多少秒没音符算打完；合奏换乐器有空档，别低于 25")
    tune.add_argument("--offset", type=float, default=-110, help="建鼓提前量 ms，负=提前")
    tune.add_argument("--roffset", type=float, default=-110, help="阮提前量 ms")
    tune.add_argument("--rec", help=f"录像目录，默认 {REC}")

    def add(name, func, help, *parents):
        p = sp.add_parser(name, help=help, parents=parents)
        p.set_defaults(func=func)
        return p
    p = add("pick", lambda a: show(pick(a.name)), "曲谱页：选乐器")
    p.add_argument("name", nargs="?", choices=PLAYABLE, help="自己的乐器，不给就建鼓优先")
    add("go", cmd_go, "曲谱页：打这一首（乐器不会打就先自动换），停在结算页", dev, speed, tune)
    p = add("all", cmd_all, "曲谱页：从这一首起连打几首，没通关重打一次，再不过就停", dev, speed, tune)
    p.add_argument("count", type=int)
    add("back", lambda a: show(back()), "从结算、奖励、对话点回曲谱页")
    add("next", lambda a: show(next_song()), "翻到下一首，点掉对话")
    p = add("rec", lambda a: core("rec", *device(a), a.sec, a.dir), "只录不打，存半尺寸 jpg，文件名=毫秒", dev)
    p.add_argument("sec", type=float)
    p.add_argument("dir")
    p = add("sheet", lambda a: core("sheet", a.dir, a.out, a.start, a.end, "-n", a.n, "--roi", a.roi), "把录像的一段拼成一张图")
    for x in ("dir", "out"):
        p.add_argument(x)
    p.add_argument("start", type=int, help="起 ms")
    p.add_argument("end", type=int, help="止 ms")
    p.add_argument("-n", type=int, default=40, help="最多几张")
    p.add_argument("--roi", default="0,0,720,1280", help="x,y,w,h，设备坐标")
    p = add("judge", lambda a: core("judge", a.dir, a.out, "--dt", a.dt), "拼出每一下敲完后的判定字（建鼓）")
    for x in ("dir", "out"):
        p.add_argument(x)
    p.add_argument("--dt", type=int, default=220, help="敲完后多少 ms 的画面")
    p = add("check", lambda a: core("check", a.dir, "--v", a.v, "--rv", a.rv), "离线列出录像里认到的音符，不连模拟器", speed)
    p.add_argument("dir")
    a = ap.parse_args()
    CFG = maa.load_cfg()
    try:
        a.func(a)
    except RuntimeError as e:
        sys.exit(f"✗ {e}")


if __name__ == "__main__":
    main()
