"""Night Crossing / 夜航. A tiny original, offline illustration with a synthetic soundtrack.

Draw the scenery, moving rigging and water locally. No fonts, stock video,
speech service, image downloads or model calls. The guide below is a storyboard,
not a test of a model's recognition.
"""
from array import array
from math import cos, sin, pi, sqrt, exp
import random
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

W, H, FPS, SECONDS = 1024, 576, 20, 20
INK, RED, WHITE, GOLD = "132839", "e95537", "fff3ce", "ffcf73"


def mix(a, b, t):
    t = max(0, min(1, t))
    return bytes(round(x + (y - x) * t) for x, y in zip(bytes.fromhex(a), bytes.fromhex(b))).hex()


class Art:
    def __init__(self, t):
        self.t = t
        self.rows = [bytearray(W * 3) for _ in range(H)]

    def bar(self, x, y, w, h, c):
        l, r = max(0, round(x)), min(W, round(x+w))
        if r <= l:
            return
        line = bytes.fromhex(c) * (r-l)
        for j in range(max(0, round(y)), min(H, round(y+h))):
            self.rows[j][3*l:3*r] = line

    def disc(self, x, y, r, c, ry=None):
        ry = ry or r
        for j in range(max(0, round(y-ry)), min(H, round(y+ry)+1)):
            dx = r * sqrt(max(0, 1 - ((j-y)/ry)**2))
            self.bar(x-dx, j, 2*dx, 1, c)

    def poly(self, color, *pts):
        sides = [(min(y,u),max(y,u),x,y,(z-x)/(u-y))
                 for (x,y),(z,u) in zip(pts, pts[1:]+pts[:1]) if y != u]
        if not sides:
            return
        for j in range(max(0,round(min(v[0] for v in sides))), min(H,round(max(v[1] for v in sides))+1)):
            cuts = sorted(x+(j-y)*d for lo,hi,x,y,d in sides if lo <= j < hi)
            for a,b in zip(cuts[::2],cuts[1::2]):
                self.bar(a,j,b-a,1,color)

    def flock(self, x, y, z):
        for n, (dx,dy) in enumerate([(0,0),(47,-21),(88,12),(75,32)]):
            u = x+dx*z
            v = y+dy*z+sin(self.t*2+n)*4
            wing = cos(self.t*4+n)*9*z
            self.poly(INK,(u-14*z,v-wing),(u-5*z,v-3),(u,v),(u+6*z,v-3),
                      (u+16*z,v-wing),(u+4*z,v+1),(u,v+4),(u-5*z,v))

    def sky(self, horizon, sun):
        t = self.t
        for j in range(horizon):
            self.bar(0,j,W,1,mix("193754","75a4ac",j/horizon*1.6) if j<horizon*.625
                     else mix("75a4ac","ff9968",(j/horizon-.625)/.375))
        rnd=random.Random(83)
        for _ in range(90):
            x,y=rnd.randrange(W),rnd.randrange(horizon//2)
            self.bar(x,y,rnd.choice([1,2]),2,"98b2b9")
        x,y,r=sun
        self.disc(x,y,r,"ffda89")
        self.disc(x,y-4,r-5,"ffe4a6")
        for i in range(12):
            left = (rnd.uniform(0,1300)-t*3*(i%3+1))%1400-250
            h = rnd.randrange(int(horizon*.34), int(horizon*.89))
            w = rnd.randrange(95,320)
            shade=mix("7aa1ac","f5a479",h/horizon*1.32-.4)
            self.poly(shade,(left,h),(left+w*.25,h-4),(left+w*.45,h-7),(left+w*.6,h-4),(left+w,h),(left+w*.55,h+2))
        for i,c in enumerate(["66818c","496d7a","325364"]):
            pts=[(x,horizon-12-(2-i)*10-abs(21*sin(x/95+i)+16*cos(x/66-2*i))+rnd.randrange(9))
                 for x in range(0,W+12,12)]
            self.poly(c,(0,horizon+1),*pts,(W,horizon+1))
        for i in range(70):
            x=rnd.randrange(W)
            self.bar(x,horizon-rnd.randrange(4,18),rnd.randrange(2,10),22,"315366")
            self.bar(x,horizon-6,2,2,GOLD)

    def sea(self, horizon, sun):
        t=self.t
        for j in range(horizon,H):
            self.bar(0,j,W,1,mix("497e86","112939",((j-horizon)/(H-horizon))**.7))
        rnd=random.Random(22)
        for _ in range(480):
            y=rnd.randrange(horizon,H)
            off=1.5*sin(t*2+y*.73)+cos(t*4+y)
            x=rnd.randrange(W)+off*2
            w=rnd.uniform(3,62)*(0.4+(y-horizon)/(H-horizon))
            self.bar(x,y+off,w,rnd.choice([1,1,2]),rnd.choice(["275261","639394","214053"]))
        for j in range(horizon,H,3):
            k=(j-horizon)/(H-horizon)
            x=sun+16*sin(t*2+j*.6)+k*rnd.uniform(-90,90)
            w=rnd.uniform(2,90)*(1.1-k*.8)
            if rnd.random()>k*.85:
                self.bar(x-w/2,j+sin(t+j*.2),w,1.8,mix("ffcf83","577f7e",k))

    def lighthouse(self, x, y):
        t=self.t
        for i in range(4):
            q=117-i*28
            self.poly(WHITE if i%2 else "de513c",(x-33+i*3,y+q),(x-30+i*3,y+q-29),
                      (x+30-i*3,y+q-29),(x+33-i*3,y+q))
        self.poly("293c4b",(x-18,y+3),(x-8,y+3),(x-12,y+118),(x-34,y+118))
        self.bar(x-3,y+36,8,15,INK)
        self.bar(x-3,y+89,10,20,INK)
        self.bar(x-27,y-1,54,8,INK)
        self.bar(x-22,y-32,44,31,INK)
        on=any(a<=t<b for a,b in [(1,1.75),(2.25,3),(15.5,16.25),(16.75,17.5)])
        self.bar(x-15,y-26,30,22,GOLD if on else "789898")
        if on:
            self.poly("b5b695",(x,y-25),(x+510,y-56),(x+620,y+8),(x,y-5))
            self.poly("d1c398",(x,y-23),(x+526,y-37),(x+611,y-5),(x,y-9))
            self.disc(x,y-15,9,WHITE)
        self.bar(x+12,y-30,3,28,INK)
        self.poly(INK,(x-31,y-30),(x,y-55),(x+31,y-30))
        self.poly(RED,(x-9,y-31),(x,y-54),(x+31,y-31))
        self.bar(x-1,y-70,3,22,INK)
        self.disc(x,y-70,3,INK)
        self.bar(x-36,y-9,72,2,INK)
        for dx in range(-35,36,10):
            self.bar(x+dx,y-9,2,14,INK)

    def tug(self, x, y, s):
        t=self.t
        y+=2.2*s*sin(3.6*t)
        def box(dx,dy,w,h,c):
            self.bar(x+dx*s,y+dy*s,w*s,h*s,c)
        def p(c,*pt):
            self.poly(c,*[(x+dx*s,y+dy*s) for dx,dy in pt])
        for i in range(9):
            k=(i*31+t*42)%240
            box(73+k,-3+i%3*2+sin(k/15),26+7*sin(k/16),1,"a8c5b7")
        box(-7,-101,2,73,INK)
        p(RED,(-6,-100),(5,-99),(17,-101+sin(t*9)),(31,-97+sin(t*8)),(16,-90),(5,-92),(-6,-90))
        box(27,-80,18,48,INK)
        box(25,-84,22,10,"d74932")
        box(-42,-57,62,33,"efd8a9")
        box(-48,-61,74,5,INK)
        box(-39,-52,55,16,INK)
        for i in range(4):
            box(-36+i*13,-50,9,12,GOLD)
        box(-50,-34,105,17,"ffefbf")
        for i in range(4):
            self.disc(x+(-39+20*i)*s,y-26*s,4*s,INK)
        p(INK,(-92,-28),(-58,-25),(84,-22),(75,0),(-63,0),(-76,-6))
        p(RED,(-89,-24),(-50,-21),(80,-18),(76,-9),(-79,-11))
        for dx in (-52,42):
            self.disc(x+dx*s,y-16*s,8*s,INK)
            self.disc(x+dx*s,y-16*s,4*s,"ce593e")
        for i in range(20):
            offset=sin(i*63+t*3)*10
            box(-59+offset+i*4,2+i*1.1,abs(43-i*2),1,"ad6952" if i%3==0 else "204656")
        p("d7dfbe",(-82,-6),(-64,-2),(-27,0),(-79,1))

    def buoy(self, x, y, s):
        y+=s*4*sin(3*self.t)
        self.bar(x-2*s,y-54*s,4*s,44*s,INK)
        self.disc(x,y-53*s,5*s,GOLD)
        self.disc(x,y-6*s,17*s,RED,15*s)
        self.bar(x-17*s,y-6*s,34*s,5*s,WHITE)
        self.bar(x-19*s,y+1*s,38*s,6*s,INK)
        for i in range(8):
            self.bar(x+(sin(i*2+self.t*3)*4-11)*s,y+(9+2*i)*s,(23-i*2)*s,1.3,RED if i%2 else "4b7c81")

    def paint(self):
        t=self.t
        if t<6 or t>=14:
            self.sky(370,(747,260,86))
            self.sea(370,747)
            self.lighthouse(202,194)
            self.poly(INK,(0,290),(59,297),(72,312),(150,301),(219,305),(258,322),(289,341),
                      (312,339),(346,364),(387,376),(408,391),(0,398))
            self.poly("25404c",(0,316),(78,335),(128,315),(181,325),(221,362),(298,380),(0,394))
            self.poly("243b47",(0,423),(119,391),(206,391),(274,416),(290,426),(0,465))
            for i in range(16):
                self.bar(130+18*sin(i*13+t*2),396+i*3,98-i*5,2,"345963")
            if t>=14:
                self.tug(525-(t-14)*35,415,.97)
            self.buoy(832,466,.95)
            self.flock(400+t*27,94+12*cos(t*.8),.83)
            self.poly(INK,(0,510),(108,528),(202,566),(294,576),(0,576))
        else:
            self.sky(312,(257,221,145))
            self.sea(312,257)
            self.tug(1055-(t-6)*101,367,2.62)
            self.buoy(735+(t-6)*15,490,2.8)
            self.flock(45+(t-6)*70,85,1.06)
        return b''.join(self.rows)


def soundtrack(path):
    rate=24000
    rnd=random.Random(301)
    tape=array('h')
    sea=0.
    for n in range(SECONDS*rate):
        t=n/rate
        sea=.968*sea+.032*rnd.uniform(-1,1)
        x=sea*(.14+.06*cos(t*3))+.005*sin(2*pi*52*t)
        for start,d in ((3.55,1.28),(5.2,.54)):
            u=t-start
            if 0<u<d+.36:
                a=min(1,u*13)*exp(-max(0,u-d)*12)
                x+=a*(.21*sin(2*pi*147*u)+.14*sin(2*pi*220*u)+.05*sin(2*pi*293*u))
        if 5<t<19:
            x+=min(1,(t-5)/3,(19-t)/6)*(.035*sin(2*pi*74*t)+.05*sin(2*pi*58*t))*(.6+.4*sin(t*22))
        for start in (9.6,10.2,11.1):
            u=t-start
            if 0<u<2.4:
                x+=min(1,u*300)*exp(-2.95*u)*(.22*sin(2*pi*984*u)+.103*sin(2*pi*1475*u)+.056*sin(2*pi*2300*u))
        tape.append(int(30000*x*min(1,t*3,(SECONDS-t)*3)))
    if sys.byteorder=='big':
        tape.byteswap()
    with wave.open(str(path),'wb') as f:
        f.setparams((1,2,rate,0,'NONE','not compressed'))
        f.writeframes(tape.tobytes())


def movie(path):
    with tempfile.TemporaryDirectory() as tmp:
        wav=Path(tmp)/"sea.wav"
        soundtrack(wav)
        cmd=["ffmpeg","-v","error","-n","-f","rawvideo","-s",f"{W}x{H}","-pix_fmt","rgb24",
             "-framerate",str(FPS),"-i","pipe:0","-i",str(wav),"-c:v","libx264","-preset","veryfast",
             "-crf","16","-pix_fmt","yuv420p","-c:a","aac","-b:a","96k","-movflags","+faststart",str(path)]
        with subprocess.Popen(cmd, stdin=subprocess.PIPE) as proc:
            try:
                for i in range(SECONDS*FPS):
                    proc.stdin.write(Art(i/FPS).paint())
            except BrokenPipeError:
                pass
            finally:
                proc.stdin.close()
            if proc.wait():
                raise RuntimeError("FFmpeg 生成演示失败。请检查 libx264、AAC 编码与存储空间。")


def demo(out, lang="zh"):
    from .viewer import build
    out=Path(out).expanduser().resolve()
    if out.exists() and any(out.iterdir()):
        raise ValueError(f"Choose an empty directory: {out}" if lang == "en" else f"已有演示或其他文件。请打开已有 index.html，或用 --out 选空目录。{out}")
    out.mkdir(parents=True,exist_ok=True)
    video=out/"night.mp4"
    print("Rendering Night Crossing locally…" if lang=="en" else "正在本机绘制并合成 20 秒短片《夜航》…",flush=True)
    movie(video)
    from core.output import LAYOUTS
    doc=out/LAYOUTS[lang].document
    doc.write_bytes(Path(__file__).with_name("story."+lang+".md").read_bytes())
    title="夜航 · 分镜示例" if lang=="zh" else "Night Crossing · storyboard"
    build(doc,out/"index.html",video,title,lang)
