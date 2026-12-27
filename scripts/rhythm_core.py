"""音游的识别、敲击和录像分析。不直接运行，由 rhythm.py 用 MaaYuan 自带的 Python 调起（要 numpy、PIL）。
截图和多指触摸走 MuMu 的 external_renderer_ipc.dll：约 60fps，daemon 的截图太慢跟不上音符。
坐标都是 720x1280；识别和录像用半尺寸图（360x640）。"""
import argparse
import collections
import ctypes
import glob
import os
import queue
import sys
import threading
import time

import numpy as np
from PIL import Image, ImageDraw

LOG = "last.log"  # 在录像目录里
NO_NOTE = 40      # 开头这么多秒没看到音符就退出：多半没开起来（次数不够、弹窗），或者界面变了


# ---------------------------------------------------------------- MuMu

class Nemu:
    def __init__(self, root, dll, index, display=0):
        self.d = ctypes.CDLL(dll)
        self.d.nemu_connect.argtypes = [ctypes.c_wchar_p, ctypes.c_int]
        self.c = self.d.nemu_connect(root, index)
        if not self.c:
            raise RuntimeError(f"连不上 MuMu {index} 号实例：没开，或者实例号不对（--index）")
        self.disp = display
        w, h = ctypes.c_int(), ctypes.c_int()
        r = self.d.nemu_capture_display(self.c, display, 0, ctypes.byref(w), ctypes.byref(h), None)
        if r:
            raise RuntimeError(f"取分辨率失败 {r}（开了「后台保活」的话换 --display 试）")
        self.w, self.h = w.value, h.value
        if (self.w, self.h) != (720, 1280):
            raise RuntimeError(f"分辨率是 {self.w}x{self.h}，要 720x1280 竖屏")
        self.n = self.w * self.h * 4
        self.buf = (ctypes.c_ubyte * self.n)()

    def shot(self):
        """RGB ndarray (h,w,3)"""
        w, h = ctypes.c_int(self.w), ctypes.c_int(self.h)
        r = self.d.nemu_capture_display(self.c, self.disp, self.n, ctypes.byref(w), ctypes.byref(h), self.buf)
        if r:
            raise RuntimeError(f"截图失败 {r}")
        return np.frombuffer(self.buf, np.uint8).reshape(self.h, self.w, 4)[::-1, :, :3].copy()

    def down(self, x, y, finger=1):
        self.d.nemu_input_event_finger_touch_down(self.c, self.disp, finger, int(x), int(y))

    def up(self, finger=1):
        self.d.nemu_input_event_finger_touch_up(self.c, self.disp, finger)


# ---------------------------------------------------------------- 建鼓识别

DRUM_HIT = 860                                   # 判定线 y
DRUM_RED, DRUM_WHITE = [(290, 1180), (430, 1180)], [(110, 1170), (610, 1170)]  # 鼓面、鼓边的左右手
Y0, Y1 = 172, 474                                # 音符轨道（半尺寸）


def runs(m, gap=2):
    out = []
    idx = np.flatnonzero(m)
    if not len(idx):
        return out
    s = p = idx[0]
    for i in idx[1:]:
        if i - p > gap + 1:
            out.append((s, p))
            s = i
        p = i
    out.append((s, p))
    return out


def _big_masks(p):
    p = p.astype(np.int16)
    r, g, b = p[..., 0], p[..., 1], p[..., 2]
    return (r > 170) & (r - b > 30), (r > 225) & (g > 222) & (b > 222)


def drum_notes(h):
    """半尺寸 RGB → [(类型, y中心, y顶)]，y 是 720x1280 坐标。
    类型：r/w 单红/单白，R/W 双红/双白，L/K 红/黄连打条（y中心=头，y顶=尾，没露出来是 None）"""
    a = h[Y0:Y1, 166:170].astype(np.int16).mean(1)
    r, g, b = a[:, 0], a[:, 1], a[:, 2]
    red = (r > 200) & (r - b > 45) & (g < 208)
    wh = (r > 238) & (g > 238) & (b > 238)
    yel = (r > 235) & (g > 212) & (g < 238) & (b > 155) & (b < 190)
    bar = lambda c, s, e: (c, (e + Y0 - 13) * 2, (s + Y0 + 13) * 2 if s > 14 else None)
    res = [bar("K", s, e) for s, e in runs(yel) if e - s >= 45]
    last = -99
    for s, c, e in sorted([(s, "r", e) for s, e in runs(red)] + [(s, "w", e) for s, e in runs(wh)]):
        n = e - s + 1
        if n < (14 if c == "r" else 8) or s <= 1 and n < 62:
            continue
        if n >= 62 and c == "r":
            res.append(bar("L", s, e))
            continue
        top = s + Y0
        if top - last < 20:                      # 大鼓点被鼓槌切成两截的下半截
            continue
        # 大小看宽度：离中心 21~24 像素的地方，小鼓点是背景，大鼓点还是本色
        k, rows = 0 if c == "r" else 1, slice(top + 12, top + 22)
        big = max(_big_masks(h[rows, 157:161])[k].mean(), _big_masks(h[rows, 200:204])[k].mean()) > .5
        if n < 14 and not big:
            continue
        last = top
        res.append((c.upper() if big else c, (top + (23 if big else 12)) * 2, top * 2))
    return res


# ---------------------------------------------------------------- 阮识别

CX, CY, RING = 179, 431, 135                     # 圆心、判定圈半径（半尺寸）
ANG = [0, 36, 72, 108, 144, 180, 216, 324]       # 扇区角度，0=右，顺时针
R = np.arange(14, 150)


def _ray(a):
    t = np.deg2rad(a)
    return (CY + R * np.sin(t)).round().astype(int), (CX + R * np.cos(t)).round().astype(int)


RAYS = {a: (_ray(a - 9), _ray(a + 9), _ray(a)) for a in ANG}
RUAN_XY = {a: (int(2 * (CX + RING * np.cos(np.deg2rad(a)))), int(2 * (CY + RING * np.sin(np.deg2rad(a))))) for a in ANG}


def _ruan_red(p):
    p = p.astype(np.int16)
    return (p[..., 0] > 200) & (p[..., 0] - p[..., 2] > 60) & (p[..., 0] - p[..., 1] > 50)


def is_ruan(h):
    """看 (360,1200) 附近：建鼓是鼓面红，阮是灰白"""
    p = h[596:604, 176:184].reshape(-1, 3).mean(0)
    return bool(p[0] - p[2] < 25)


def ruan_arcs(h):
    """半尺寸 RGB → [(扇区角度, 弧半径, 连线朝内, 连线朝外)]"""
    out = []
    for a in ANG:
        A, B, C = RAYS[a]
        line, idx = _ruan_red(h[C]), np.flatnonzero(_ruan_red(h[A]) & _ruan_red(h[B]))
        if not len(idx):
            continue
        for x in np.split(idx, np.flatnonzero(np.diff(idx) > 3) + 1):
            if len(x) < 2:
                continue
            i = x[0]
            inner, outer = line[max(0, i - 9):max(0, i - 2)], line[x[-1] + 3:x[-1] + 10]
            out.append((a, int(R[int(x.mean())]), bool(len(inner) >= 5 and inner.mean() > .6), bool(len(outer) >= 5 and outer.mean() > .6)))
    return out


# ---------------------------------------------------------------- 演奏

def now():
    return time.perf_counter() * 1000


def kind(k):
    return max(set(k["c"]), key=k["c"].count)


def due(k):
    """到判定线的时刻。长条识别到的是「连打!」字的上沿，比条头晚约 165ms"""
    return float(np.median(k["T"])) - (165 if kind(k) in "LK" else 0)


class Player:
    """每帧识别音符、推算到判定线的时刻，多帧取中位数；敲击在另外的线程里按时刻执行。"""

    def __init__(self, opt, cap, drum, ruan):
        self.o, self.cap, self.tch, self.tr = opt, cap, drum, ruan  # 三个连接分开，互不阻塞
        self.lock, self.stop = threading.Lock(), False
        self.drums, self.arcs, self.held = [], [], {}  # held: 扇区 -> 抬手时刻
        self.log, self.hand, self.t0, self.frames = [], 0, now(), 0

    # -- 建鼓
    def tap(self, pts, hold):
        for i, p in enumerate(pts):
            self.tch.down(*p, i + 1)
        time.sleep(hold / 1000)
        for i in range(len(pts)):
            self.tch.up(i + 1)

    def hit(self, c):
        P = DRUM_RED if c in "rRL" else DRUM_WHITE
        if c in "RW":
            return self.tap(P, 28)
        self.hand ^= 1
        self.tap([P[self.hand]], 28)

    def next_due(self, k):
        with self.lock:
            x = [due(j) for j in self.drums if not j["done"] and j is not k and len(j["T"]) >= 12 and due(j) > due(k) + 300]
        return min(x) if x else 1e15

    def drum_loop(self):
        off = self.o.offset
        while not self.stop:
            with self.lock:
                ready = [k for k in self.drums if not k["done"] and len(k["T"]) >= 12]
                k = min(ready, key=due) if ready else None
            if k is None:
                time.sleep(.003)
                continue
            dt = due(k) + off - now()
            if dt > 6:
                time.sleep(min(dt - 4, 8) / 1000)
                continue
            while now() < due(k) + off:
                pass
            k["done"] = True
            c = kind(k)
            if c in "LK":
                end = lambda: float(np.median(k["E"])) if k["E"] else due(k) + 6000  # 尾巴可能还没露出来，边打边更新
                n = 0
                while now() < min(end() + 90, self.next_due(k) + off - 60):  # 每 250ms 固定算一下，要吃满到条尾
                    self.tap(DRUM_RED if c == "L" else DRUM_WHITE, 25)
                    time.sleep(.025)
                    n += 1
                self.log.append((round(due(k) - self.t0), c, round(end() - due(k)), n))
            else:
                self.hit(c)
                self.log.append((round(due(k) - self.t0), c, len(k["T"]), round(now() - due(k) - off)))

    def see_drum(self, ns, t):
        hit_at = lambda y: t + (DRUM_HIT - y) / self.o.v
        for c, y, ty in ns:
            lo, hi = (380, 700) if c in "LK" else (375, 720)  # 再往下是敲击光效，会误认
            if not lo < y < hi:
                continue
            Ti, grp = hit_at(y), "r" if c in "rRL" else "w"
            m = [k for k in self.drums if abs(float(np.median(k["T"])) - Ti) < 70 and k["g"] == grp]
            if m:
                k = min(m, key=lambda k: abs(due(k) - Ti))
            else:
                # 连打进行中的残影（文字把长条切断）不当新音符
                if any(k["E"] and due(k) + 70 < Ti < float(np.median(k["E"])) + 90 for k in self.drums):
                    continue
                k = dict(T=[], c=[], E=[], g=grp, done=False)
                self.drums.append(k)
            if not k["done"]:
                k["T"].append(Ti)
                k["c"].append(c)
            if c in "LK" and ty:
                k["E"].append(hit_at(ty))
        for c, _, ty in ns:                      # 长条的尾巴在头到达之后才露出来：继续补
            if c in "LK" and ty:
                e = hit_at(ty)
                for k in self.drums:
                    if kind(k) == c and due(k) - 20 < t < due(k) + 6000 and not (k["E"] and abs(np.median(k["E"]) - e) > 200):
                        k["E"].append(e)

    # -- 阮：每个扇区一根手指
    def ruan_loop(self):
        while not self.stop:
            t = now()
            with self.lock:
                ready = [k for k in self.arcs if not k["done"] and len(k["T"]) >= 8]
            for k in ready:
                Tk = float(np.median(k["T"])) + self.o.roffset
                if t < Tk:
                    continue
                k["done"] = True
                a, n = k["a"], len(k["T"])
                f, head, tail = 3 + ANG.index(a), k["i"] / n > .35, k["o"] / n > .35
                if tail and a in self.held and not head:  # 长按的尾巴
                    self.held[a] = t + 20
                    self.log.append((round(Tk - self.t0), f"阮{a}尾", n))
                    continue
                if a in self.held:
                    self.tr.up(f)
                    time.sleep(.012)
                self.tr.down(*RUAN_XY[a], f)
                self.held[a] = t + 6000 if head else t + 45
                self.log.append((round(Tk - self.t0), f"阮{a}" + ("长" if head else ""), n, round(t - Tk)))
            for a in [a for a, e in self.held.items() if now() >= e]:
                self.tr.up(3 + ANG.index(a))
                self.held.pop(a)
            time.sleep(.002)

    def see_ruan(self, arcs, t):
        for a, r, i, o in arcs:
            if not 22 < r < 118:
                continue
            Ti = t + (137 - r) / self.o.rv
            k = next((k for k in self.arcs if k["a"] == a and abs(float(np.median(k["T"])) - Ti) < 75), None)
            if k is None:
                k = dict(a=a, T=[], i=0, o=0, done=False)
                self.arcs.append(k)
            if not k["done"]:
                k["T"].append(Ti)
                k["i"] += i
                k["o"] += o

    # -- 主循环
    def run(self):
        save, savers = saver(self.o.rec, 4)
        for f in (self.drum_loop, self.ruan_loop):
            threading.Thread(target=f, daemon=True).start()
        last = now()
        try:
            while now() - self.t0 < self.o.max * 1000:
                a = self.cap.shot()
                t, h = now(), a[::2, ::2]
                self.frames += 1
                if self.frames % 3 == 0:
                    save(int(t - self.t0), h.copy())
                ruan = is_ruan(h)
                seen = ruan_arcs(h) if ruan else drum_notes(h)
                with self.lock:
                    (self.see_ruan if ruan else self.see_drum)(seen, t)
                    pending = any(not k["done"] and len(k["T"]) >= 8 for k in self.arcs) or any(not k["done"] and len(k["T"]) >= 12 for k in self.drums)
                if pending:
                    last = t
                if now() - last > (self.o.idle if self.log else NO_NOTE) * 1000:
                    break
        finally:
            self.stop = True
            time.sleep(.2)
            for a in list(self.held):            # 别留着按住的手指
                self.tr.up(3 + ANG.index(a))
            savers()
            self.write_log()

    def write_log(self):
        with open(os.path.join(self.o.rec, LOG), "w", encoding="utf-8") as f:
            print("帧", self.frames, "fps", round(self.frames / (now() - self.t0) * 1000), "敲了", len(self.log), "offset", self.o.offset, file=f)
            print(" | ".join(" ".join(map(str, x)) for x in self.log), file=f)


# ---------------------------------------------------------------- 录像和分析

def saver(out, n):
    """→ (存一帧, 收尾)。文件名是毫秒"""
    os.makedirs(out, exist_ok=True)
    q = queue.Queue()

    def work():
        while (x := q.get()):
            Image.fromarray(x[1]).save(f"{out}/{x[0]:06d}.jpg", quality=75)
    ths = [threading.Thread(target=work, daemon=True) for _ in range(n)]
    for t in ths:
        t.start()

    def finish():
        for _ in ths:
            q.put(None)
        for t in ths:
            t.join()
    return lambda ms, img: q.put((ms, img)), finish


def frames(d):
    f = sorted(glob.glob(glob.escape(d) + "/*.jpg"))
    if not f:
        sys.exit(f"{d} 里没有录像")
    return [(int(os.path.basename(x)[:-4]), x) for x in f]


def read_log(d):
    with open(os.path.join(d, LOG), encoding="utf-8") as f:
        lines = f.read().split("\n")
    return [x.split() for x in lines[1].split(" | ") if x]


def cmd_play(o):
    if os.path.isdir(o.rec):                     # 只清自己录的帧，目录里别的东西不动
        for x in glob.glob(glob.escape(o.rec) + "/[0-9]*.jpg"):
            os.remove(x)
    con = [Nemu(o.root, o.dll, o.index, o.display) for _ in range(3)]
    p = Player(o, *con)
    p.run()
    if not p.log:
        sys.exit(f"✗ {NO_NOTE} 秒没看到能认的音符：看画面是不是弹窗、次数不够，或者界面和以前不一样")


def cmd_rec(o):
    cap = Nemu(o.root, o.dll, o.index, o.display)
    save, finish = saver(o.dir, 6)
    t0, n = now(), 0
    while (t := now() - t0) < o.sec * 1000:
        save(int(t), cap.shot()[::2, ::2].copy())
        n += 1
    finish()
    print(f"{n} 帧 → {o.dir}")


def cmd_sheet(o):
    f = [(t, x) for t, x in frames(o.dir) if o.start <= t <= o.end]
    if not f:
        sys.exit("这段时间没有录像")
    f = f[::max(1, len(f) // o.n)][:o.n]
    x, y, w, h = [v // 2 for v in o.roi]
    W, H = 150, max(1, round(150 * h / w))
    s = Image.new("RGB", (10 * W, (len(f) + 9) // 10 * H))
    for i, (t, p) in enumerate(f):
        im = Image.open(p).crop((x, y, x + w, y + h)).resize((W - 2, H - 2))
        ImageDraw.Draw(im).text((2, 2), str(t), fill=(255, 0, 0))
        s.paste(im, (i % 10 * W, i // 10 * H))
    s.save(o.out)
    print(o.out)


ASCII = str.maketrans("阮长尾", "zLE")          # 图上的默认字体没有中文


def cmd_judge(o):
    f, L = frames(o.dir), read_log(o.dir)
    s = Image.new("RGB", (12 * 128, (len(L) + 11) // 12 * 125))
    for i, p in enumerate(L):
        m = int(p[0]) - 110 + o.dt + (int(p[2]) if p[1] in "LK" else 0)
        im = Image.open(min(f, key=lambda x: abs(x[0] - m))[1]).crop((20, 350, 270, 490)).resize((126, 122))
        ImageDraw.Draw(im).text((2, 1), f"{p[0]} {p[1].translate(ASCII)}", fill=(200, 0, 0))
        s.paste(im, (i % 12 * 128, i // 12 * 125))
    s.save(o.out)
    print(o.out)


def cmd_check(o):
    """离线跑一遍识别，不连模拟器"""
    c = {}
    for ms, x in frames(o.dir):
        h = np.asarray(Image.open(x))
        if is_ruan(h):
            got = [(f"阮{a}", (137 - r) / o.rv) for a, r, _, _ in ruan_arcs(h) if 22 < r < 118]
        else:
            got = [(n[0], (DRUM_HIT - n[1]) / o.v) for n in drum_notes(h) if 380 < n[1] < 720]
        for name, dt in got:
            T, grp = ms + dt, name if name[0] == "阮" else "鼓"
            k = next((k for k in c if k[1] == grp and abs(k[0] - T) < 60), None) or (T, grp)
            c.setdefault(k, collections.Counter())[name] += 1
    for (T, _), v in sorted(c.items()):
        if sum(v.values()) > 4:
            print(round(T), " ".join(f"{a}x{n}" for a, n in v.most_common()))


def main():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    dev = argparse.ArgumentParser(add_help=False)
    for a in ("--root", "--dll"):
        dev.add_argument(a, required=True)
    for a in ("--index", "--display"):
        dev.add_argument(a, type=int, default=0)
    p = sp.add_parser("play", parents=[dev])
    p.add_argument("--rec", required=True)
    for a in ("--max", "--idle", "--offset", "--roffset", "--v", "--rv"):
        p.add_argument(a, type=float, required=True)
    p = sp.add_parser("rec", parents=[dev])
    p.add_argument("sec", type=float)
    p.add_argument("dir")
    p = sp.add_parser("sheet")
    p.add_argument("dir")
    p.add_argument("out")
    p.add_argument("start", type=int)
    p.add_argument("end", type=int)
    p.add_argument("-n", type=int, default=40)
    p.add_argument("--roi", type=lambda s: [int(v) for v in s.split(",")], default=[0, 0, 720, 1280])
    p = sp.add_parser("judge")
    p.add_argument("dir")
    p.add_argument("out")
    p.add_argument("--dt", type=int, default=220)
    p = sp.add_parser("check")
    p.add_argument("dir")
    for a in ("--v", "--rv"):
        p.add_argument(a, type=float, required=True)
    o = ap.parse_args()
    try:
        globals()["cmd_" + o.cmd](o)
    except RuntimeError as e:
        sys.exit(f"✗ {e}")


if __name__ == "__main__":
    main()
