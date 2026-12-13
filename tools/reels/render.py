#!/usr/bin/env python3
"""Рилс в стиле «дизайнер монтирует в Figma» (seqwoia): шапка + бейдж, печать текста у стены,
Figma-рамки с капсом, стеклянный тумблер, зум с чипом, майндмап, интерфейсные звуки.
Всё про конкретный ролик лежит в JSON-конфиге (см. reel.example.json).

  python3 render.py reel.json                 # финальный mp4 (видео + голос + SFX, -14 LUFS)
  python3 render.py reel.json --shots 1,7.5   # раскадровка этих секунд в PNG, без рендера
"""
import subprocess, math, sys, os, json, re, glob, wave, numpy as np, cv2
from PIL import Image, ImageDraw, ImageFont, ImageFilter

C = json.load(open(sys.argv[1], encoding='utf-8'))
ONLY = [float(x) for x in sys.argv[sys.argv.index('--shots')+1].split(',')] if '--shots' in sys.argv else None
HERE = os.path.dirname(os.path.abspath(__file__))
SRC = C['src']; OUT = C.get('out', os.path.splitext(SRC)[0] + '_reel.mp4')
W, H, FPS = 1080, 1920, 30
SHIFT = C.get('shift', 0)          # насколько опустить кадр, чтобы над головой появилась «стена» под текст
T0, T1 = C.get('t0', 0), C['t1']
TMP = os.path.join(os.path.dirname(os.path.abspath(OUT)), '.reel_tmp'); os.makedirs(TMP, exist_ok=True)

def font_file(pattern, pkg):
    """ищет шрифт в системе, иначе тянет пакет @fontsource через npm pack"""
    for d in [os.path.join(HERE, 'fonts'), '/usr/share/fonts', os.path.expanduser('~/.fonts'), TMP]:
        hit = glob.glob(os.path.join(d, '**', pattern), recursive=True)
        if hit: return hit[0]
    subprocess.run(f'cd {TMP} && npm pack -q {pkg} >/dev/null 2>&1 && for f in *.tgz; do tar xzf "$f"; done', shell=True)
    hit = glob.glob(os.path.join(TMP, '**', pattern), recursive=True)
    if not hit: sys.exit('нет шрифта ' + pattern)
    return hit[0]
INTER_R = font_file('Inter-Regular.otf', '@fontsource/inter') if glob.glob('/usr/share/fonts/**/Inter-Regular.otf', recursive=True) else font_file('inter-cyrillic-400-normal.woff', '@fontsource/inter')
INTER_M = INTER_R.replace('Regular', 'Medium').replace('-400-', '-500-')
INTER_B = INTER_R.replace('Regular', 'Bold').replace('-400-', '-700-')
OSW = font_file('oswald-cyrillic-700-normal.woff', '@fontsource/oswald')
OSWL = OSW.replace('cyrillic', 'latin')
f_hdr = ImageFont.truetype(INTER_R, 20)
f_txt = ImageFont.truetype(INTER_M, 40)
f_chip = ImageFont.truetype(INTER_M, 30)
f_lab = ImageFont.truetype(INTER_M, 18)
f_bdg = ImageFont.truetype(INTER_M, 21)
f_mono = ImageFont.truetype(INTER_B, 30)
INK = tuple(C.get('ink', [244, 247, 250])) + (255,)   # светлый текст на тёмной/синей стене; на светлой стене [42,42,42]
BLUE = (47, 128, 237, 255)
GREEN = (52, 199, 89, 255)
def runs(t):
    return [(m.group(0), bool(re.search(r'[А-Яа-яЁё]', m.group(0)))) for m in re.finditer(r'[А-Яа-яЁё ]+|[^А-Яа-яЁё ]+', t)]
def mwidth(d, t, fc, fl):
    return sum(d.textlength(r, font=fc if c else fl) for r, c in runs(t))
def mtext(d, cx, cy, t, fc, fl, fill):
    x = cx - mwidth(d, t, fc, fl)/2
    for r, c in runs(t):
        f = fc if c else fl; d.text((x, cy), r, font=f, fill=fill, anchor='lm'); x += d.textlength(r, font=f)

def eio(x): x = max(0, min(1, x)); return 4*x*x*x if x < .5 else 1 - (-2*x+2)**3/2
def eout(x): x = max(0, min(1, x)); return 1 - (1-x)**5
def spring(x):  # лёгкий overshoot
    x = max(0, min(1, x)); return 1 - math.exp(-6*x)*math.cos(9*x) if x < 1 else 1

# ---------- печать у стены: блоки слов из конфига ----------
BLOCKS = [([(w[0], w[1]) for w in b['words']], b['end']) for b in C.get('typed', [])]

def typed(block, end, t):
    """текст, напечатанный к моменту t (по буквам в пределах звучания слова)"""
    if t < block[0][0] or t >= end: return None
    out = []
    for i, (st, w) in enumerate(block):
        if t < st: break
        nx = block[i+1][0] if i+1 < len(block) else st + .35
        d = max(.12, min(.35, nx - st))
        k = len(w) if t >= st + d else max(1, int(len(w) * (t - st) / d))
        out.append(w[:k])
    return ' '.join(out)

def wrap(d, text, font, maxw):
    ls, cur = [], ''
    for w in text.split(' '):
        t = (cur + ' ' + w).strip()
        if cur and d.textlength(t, font=font) > maxw: ls.append(cur); cur = w
        else: cur = t
    if cur: ls.append(cur)
    return ls

def shadow_text(img, xy, text, font, fill=INK, anchor='la', blur=6, alpha=110):
    d = ImageDraw.Draw(img)
    x0, y0, x1, y1 = d.textbbox(xy, text, font=font, anchor=anchor)
    pad = blur*3 + 4; bx, by = int(x0 - pad), int(y0 - pad)
    sw, sh_ = int(x1 - x0 + 2*pad), int(y1 - y0 + 2*pad)
    m = Image.new('L', (sw, sh_), 0)
    ImageDraw.Draw(m).text((xy[0]-bx, xy[1]-by+2), text, font=font, fill=alpha, anchor=anchor)
    m = m.filter(ImageFilter.GaussianBlur(blur))
    layer = Image.new('RGBA', (sw, sh_), (0, 0, 0, 0)); layer.putalpha(m)
    img.alpha_composite(layer, (max(0,bx), max(0,by)), (max(0,-bx), max(0,-by)))
    d.text(xy, text, font=font, fill=fill, anchor=anchor)

# ---------- статичные спрайты ----------
def make_header():
    im = Image.new('RGBA', (W, 140), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
    cx, cy = 82, 60
    for i in range(4):
        a = math.pi*i/4; dx, dy = 17*math.cos(a), 17*math.sin(a)
        d.line((cx-dx, cy-dy, cx+dx, cy+dy), fill=INK, width=2)
    for x, t in zip([165, 365, 655], C['header']):
        d.multiline_text((x, 46), t, font=f_hdr, fill=INK, spacing=3)
    sh = im.split()[3].filter(ImageFilter.GaussianBlur(5)).point(lambda v: v*0.45)
    base = Image.new('RGBA', im.size, (0, 0, 0, 0)); base.putalpha(sh)
    return Image.alpha_composite(base, im)

def make_badge():
    S = 170; im = Image.new('RGBA', (S, S), (0, 0, 0, 0))
    txt = C['badge'].rstrip(' ·') + ' · '; r = 64
    for i, ch in enumerate(txt):
        ang = -math.pi/2 + 2*math.pi*i/len(txt)
        g = Image.new('RGBA', (40, 40)); ImageDraw.Draw(g).text((20, 20), ch, font=f_bdg, fill=INK, anchor='mm')
        g = g.rotate(-math.degrees(ang)-90, resample=Image.BICUBIC)
        im.alpha_composite(g, (int(S/2 + r*math.cos(ang)) - 20, int(S/2 + r*math.sin(ang)) - 20))
    return im
HEADER, BADGE = make_header(), make_badge()
MONO = Image.new('RGBA', (60, 60)); ImageDraw.Draw(MONO).text((30, 30), C.get('mono', ''), font=f_mono, fill=INK, anchor='mm')

def glass(img, box, r=28, fill=(255, 255, 255, 70), outline=(255, 255, 255, 110)):
    ov = Image.new('RGBA', img.size, (0, 0, 0, 0)); d = ImageDraw.Draw(ov)
    d.rounded_rectangle(box, radius=r, fill=fill, outline=outline, width=2)
    img.alpha_composite(ov)

def cursor(d, x, y, s=1.0):
    pts = [(0,0),(0,32),(8,24),(14,37),(19,35),(13,22),(24,22)]
    d.polygon([(x+px*s, y+py*s) for px, py in pts], fill=(10,10,10,255), outline=(255,255,255,255))

def figma_frame(img, cx, cy, lines, size, t_in, t, label=True):
    """крупный узкий капс в синей рамке выделения; рамка тянется курсором 0.4 с"""
    f = ImageFont.truetype(OSW, size); fl = ImageFont.truetype(OSWL, size)
    d0 = ImageDraw.Draw(img)
    lh = int(size*1.05); ws = [mwidth(d0, l, f, fl) for l in lines]
    bw, bh = max(ws) + 40, lh*len(lines) + 18
    x0, y0 = cx - bw/2, cy - bh/2
    p = eio((t - t_in)/.4)
    x1, y1 = x0 + bw*p, y0 + bh*p
    tp = eout((t - t_in - .15)/.45)
    if tp > 0:
        lay = Image.new('RGBA', img.size, (0,0,0,0)); dl = ImageDraw.Draw(lay)
        for i, l in enumerate(lines):
            mtext(dl, cx, y0 + 9 + lh*i + lh/2, l, f, fl, INK[:3]+(int(255*tp),))
        box = (int(x0-40), int(y0-40), int(x0+bw+40), int(y0+bh+40))
        sub = lay.crop(box); sh = sub.split()[3].filter(ImageFilter.GaussianBlur(8)).point(lambda v: v*.4)
        bb = Image.new('RGBA', sub.size, (0,0,0,0)); bb.putalpha(sh)
        img.alpha_composite(bb, (box[0], box[1])); img.alpha_composite(sub, (box[0], box[1]))
    d = ImageDraw.Draw(img)
    if p > 0:
        d.rectangle((x0, y0, x1, y1), outline=BLUE, width=3)
        for hx, hy in [(x0,y0),(x1,y0),(x0,y1),(x1,y1)]:
            d.rectangle((hx-7, hy-7, hx+7, hy+7), fill=(255,255,255,255), outline=BLUE, width=2)
        if label and p >= 1:
            lab = f'{int(bw)} × {int(bh)}'; lw = d.textlength(lab, font=f_lab)
            d.rounded_rectangle((cx-lw/2-10, y1+12, cx+lw/2+10, y1+42), radius=5, fill=BLUE)
            d.text((cx, y1+27), lab, font=f_lab, fill=(255,255,255,255), anchor='mm')
        cursor(d, x1 + 4, y1 + 4)

def text_field(img, box, text, t_in, t, typing=True):
    """Figma-поле с серой рамкой и ручками, текст печатается"""
    a = eout((t - t_in)/.35)
    if a <= 0: return
    x0, y0, x1, y1 = box; cx = (x0+x1)/2; cy = (y0+y1)/2
    s = .92 + .08*spring((t - t_in)/.45)
    w2, h2 = (x1-x0)/2*s, (y1-y0)/2*s
    x0, x1, y0, y1 = cx-w2, cx+w2, cy-h2, cy+h2
    d = ImageDraw.Draw(img)
    col = (230, 236, 242, int(230*a))
    d.rectangle((x0, y0, x1, y1), outline=col, width=2)
    for hx, hy in [(x0,y0),(x1,y0),(x0,y1),(x1,y1)]:
        d.rectangle((hx-6, hy-6, hx+6, hy+6), fill=(255,255,255,int(255*a)), outline=col, width=2)
    n = len(text) if not typing else max(0, min(len(text), int(len(text)*(t - t_in - .1)/.45)))
    if n: shadow_text(img, (cx, cy), text[:n], f_chip, fill=INK[:3]+(int(255*a),), anchor='mm', blur=5, alpha=int(120*a))

def line_draw(d, p0, p1, prog, a=1):
    if prog <= 0: return
    x = p0[0] + (p1[0]-p0[0])*prog; y = p0[1] + (p1[1]-p0[1])*prog
    d.line((p0[0], p0[1], x, y), fill=(230,236,242,int(220*a)), width=2)
    d.ellipse((p0[0]-5, p0[1]-5, p0[0]+5, p0[1]+5), fill=(255,255,255,int(255*a)))
    if prog >= 1: d.ellipse((x-5, y-5, x+5, y+5), fill=(255,255,255,int(255*a)))

def toggle(img, t):
    if 'toggle' not in C: return
    g = C['toggle']; t_in, t_on, t_out = g['in'], g['on'], g['out']
    if t < t_in or t > t_out + .3: return
    a = eout((t - t_in)/.35) * (1 - eout((t - t_out)/.25))
    s = .92 + .08*spring((t - t_in)/.45)
    cx, cy = 540, g.get('y', 640); w, h = (ImageDraw.Draw(img).textlength(g['text'], font=f_chip) + 190)*s, 92*s
    glass(img, (cx-w/2, cy-h/2, cx+w/2, cy+h/2), r=h/2, fill=(255,255,255,int(75*a)), outline=(255,255,255,int(120*a)))
    d = ImageDraw.Draw(img)
    shadow_text(img, (cx-w/2+34, cy), g['text'], f_chip, fill=INK[:3]+(int(255*a),), anchor='lm', blur=5, alpha=int(110*a))
    k = eio((t - t_on)/.3)
    tw, th = 96*s, 56*s; tx = cx + w/2 - 26 - tw
    on = tuple(int(v*(k) + u*(1-k)) for v, u in zip(GREEN[:3], (120,130,140)))
    d.rounded_rectangle((tx, cy-th/2, tx+tw, cy+th/2), radius=th/2, fill=on+(int(255*a),))
    kx = tx + th/2 + (tw - th)*k
    d.ellipse((kx-th/2+5, cy-th/2+5, kx+th/2-5, cy+th/2-5), fill=(255,255,255,int(255*a)))

def zoom_chip(img, t, z):
    zz = C.get('zoom')
    if not zz: return
    t_in, t_out = zz['in'], zz['out']
    if t < t_in or t >= t_out: return
    a = eout((t - t_in)/.3)
    x, y, w, h = 120, 1020, 188, 58
    glass(img, (x, y, x+w, y+h), r=29, fill=(255,255,255,int(70*a)), outline=(255,255,255,int(120*a)))
    d = ImageDraw.Draw(img)
    d.ellipse((x+20, y+16, x+40, y+36), outline=INK[:3]+(int(255*a),), width=3)
    d.line((x+37, y+33, x+46, y+42), fill=INK[:3]+(int(255*a),), width=3)
    d.text((x+60, y+h/2), f'{int(round(z*100))} %', font=f_chip, fill=INK[:3]+(int(255*a),), anchor='lm')

def overlay(t):
    img = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    img.alpha_composite(HEADER, (0, 250))
    b = BADGE.rotate(-(t*30) % 360, resample=Image.BICUBIC)
    img.alpha_composite(b, (940-85, 310-85)); img.alpha_composite(MONO, (940-30, 310-30))
    d = ImageDraw.Draw(img)
    # печать у стены
    for blk, end in BLOCKS:
        s = typed(blk, end, t)
        if s:
            fade = 1 - eout((t - (end - .18))/.18) if t > end - .18 else 1
            for i, l in enumerate(wrap(d, s, f_txt, 440)[:3]):
                shadow_text(img, (365, 410 + i*47), l, f_txt, fill=INK[:3]+(int(255*fade),), blur=6, alpha=int(120*fade))
    toggle(img, t)
    # акценты: крупный капс в Figma-рамке; {n} в тексте = счётчик от 0 до count
    for ac in C.get('accents', []):
        if ac['in'] <= t < ac.get('out', 1e9):
            n = int(round(ac.get('count', 0)*eout((t - ac['in'])/1.1)))
            figma_frame(img, 540, ac.get('y', 470), [l.replace('{n}', str(n)) for l in ac['lines']], ac.get('size', 118), ac['in'], t)
    # майндмап: поле-корень и до 3 дочерних, каждое на своём слове
    mm = C.get('mindmap')
    if mm and mm['in'] <= t < mm['out']:
        a = 1 - eout((t - (mm['out'] - .25))/.25) if t > mm['out'] - .25 else 1
        rw = ImageDraw.Draw(img).textlength(mm['root'], font=f_chip) + 120
        root = (540 - rw/2, 380, 540 + rw/2, 446)
        text_field(img, root, mm['root'], mm['in'], t)
        kids = mm['kids'][:3]; xs = {1: [540], 2: [300, 780], 3: [200, 540, 880]}[len(kids)]
        for (txt, st), cx in zip(kids, xs):
            kw = ImageDraw.Draw(img).textlength(txt, font=f_chip) + 80
            box = (cx - kw/2, 540, cx + kw/2, 600)
            p0 = ((root[0]+root[2])/2, root[3] + 6); p1 = (cx, box[1] - 6)
            line_draw(d, p0, p1, eio((t - st + .3)/.3), a)
            text_field(img, box, txt, st, t)
        if a < 1:
            al = np.array(img); al[..., 3] = (al[..., 3]*a).astype(np.uint8); img = Image.fromarray(al)
    return img

def zoom_at(t):
    zz = C.get('zoom')
    if zz and zz['in'] <= t < zz['out']: return 1.0 + (zz['to'] - 1)*eio((t - zz['in'])/.5)
    return 1.0

# ---------- кадры ----------
def base_frame(fr, t):
    z = zoom_at(t)
    if z > 1.0:
        cw, ch = int(W/z), int(H/z); x0 = (W - cw)//2; y0 = int((H - ch)*.42)
        fr = cv2.resize(fr[y0:y0+ch, x0:x0+cw], (W, H), interpolation=cv2.INTER_LINEAR)
    out = np.empty_like(fr)
    out[SHIFT:] = fr[:H-SHIFT]
    top = cv2.resize(fr[:24], (W//4, (SHIFT+40)//4), interpolation=cv2.INTER_AREA)
    top = cv2.GaussianBlur(top, (0, 0), 9)
    top = cv2.resize(top, (W, SHIFT+40), interpolation=cv2.INTER_LINEAR)
    out[:SHIFT] = top[:SHIFT]
    # мягкий шов
    m = np.linspace(0, 1, 40, dtype=np.float32)[:, None, None]
    out[SHIFT:SHIFT+40] = (top[SHIFT:SHIFT+40]*(1-m) + fr[:40]*m).astype(np.uint8)
    return out, z

def comp(base, ov):
    a = np.asarray(ov)
    al = a[..., 3:4].astype(np.uint16)
    return ((base.astype(np.uint16)*(255 - al) + a[..., :3].astype(np.uint16)*al)//255).astype(np.uint8)

dec = subprocess.Popen(['ffmpeg', '-v', 'error', '-ss', str(T0), '-i', SRC, '-t', str(T1 - T0), '-vf', f'fps={FPS},scale={W}:{H}', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'], stdout=subprocess.PIPE)
enc = None
if not ONLY:
    enc = subprocess.Popen(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{W}x{H}', '-r', str(FPS), '-i', '-',
                            '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18', '-pix_fmt', 'yuv420p', os.path.join(TMP, 'v.mp4')], stdin=subprocess.PIPE)
i = 0; shots = []
while True:
    buf = dec.stdout.read(W*H*3)
    if len(buf) < W*H*3: break
    t = T0 + i/FPS; i += 1
    if ONLY and not any(abs(t - s) < .5/FPS for s in ONLY): continue
    fr = np.frombuffer(buf, np.uint8).reshape(H, W, 3)
    base, z = base_frame(fr, t)
    ov = overlay(t); zoom_chip(ov, t, z)
    out = comp(base, ov)
    if ONLY: shots.append((t, out))
    else: enc.stdin.write(out.tobytes())
if enc: enc.stdin.close(); enc.wait()
if ONLY:
    ims = [Image.fromarray(o).resize((360, 640)) for _, o in shots]
    sheet = Image.new('RGB', (360*len(ims), 640))
    for k, im in enumerate(ims):
        ImageDraw.Draw(im).text((8, 8), f'{shots[k][0]:.1f}s', fill=(255,255,0))
        sheet.paste(im, (360*k, 0))
    sp = os.path.splitext(OUT)[0] + '_shots.png'; sheet.save(sp); print('раскадровка:', sp); sys.exit(0)

# ---------- звук: интерфейсные SFX по событиям конфига + голос ----------
SR = 48000; D = T1 - T0; sfx = np.zeros(int(SR*D) + SR, np.float32); rng = np.random.default_rng(1)
def add(t, sig, g):
    k = int((t - T0)*SR)
    if 0 <= k < len(sfx): sfx[k:k+len(sig)] += sig[:len(sfx)-k]*g
def click(ms=6, hp=True):
    n = int(SR*ms/1000); x = rng.standard_normal(n).astype(np.float32)*np.exp(-np.linspace(0, 8, n))
    if hp: x = np.diff(np.r_[0, x]).astype(np.float32)
    return x/np.abs(x).max()
def pop(f0=520, f1=260, ms=70):
    n = int(SR*ms/1000); tt = np.arange(n)/SR; f = np.linspace(f0, f1, n)
    return (np.sin(2*np.pi*np.cumsum(f)/SR)*np.exp(-tt*45)).astype(np.float32)
def swish(ms=260):
    n = int(SR*ms/1000); x = np.convolve(rng.standard_normal(n), np.ones(40)/40, 'same')
    e = np.sin(np.linspace(0, np.pi, n))**2; x = x*e; return (x/np.abs(x).max()).astype(np.float32)
for blk, _ in BLOCKS:
    for st, _w in blk: add(st, click(5), .10)
if 'toggle' in C:
    g = C['toggle']; add(g['in'], pop(600, 420, 60), .22); add(g['on'], click(9, False), .25); add(g['on'] + .05, pop(900, 700, 40), .12); add(g['out'], pop(420, 300, 50), .10)
for ac in C.get('accents', []):
    add(ac['in'] - .05, swish(), .09); add(ac['in'] + .4, click(7, False), .22)
    if ac.get('count'):
        for k in range(12): add(ac['in'] + k*.09, click(3), .06)
if C.get('mindmap'):
    add(C['mindmap']['in'], pop(560, 380, 60), .18)
    for _t, st in C['mindmap']['kids']: add(st, pop(560, 380, 60), .18)
sw = os.path.join(TMP, 'sfx.wav'); w = wave.open(sw, 'wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
w.writeframes((np.clip(sfx, -1, 1)*32767).astype(np.int16).tobytes()); w.close()
mus = C.get('music')   # необязательно: фоновый трек, ляжет на -26 LUFS под голос
inp = ['-i', os.path.join(TMP, 'v.mp4'), '-ss', str(T0), '-t', str(D), '-i', SRC, '-i', sw]
fc = '[1:a]highpass=f=70,acompressor=threshold=-20dB:ratio=3:attack=5:release=120[v];'
if mus:
    inp += ['-stream_loop', '-1', '-i', mus]
    fc += f'[3:a]loudnorm=I=-30,afade=t=in:d=1,afade=t=out:st={max(0, D-1.5)}:d=1.5[m];[v][2:a][m]amix=inputs=3:normalize=0'
else:
    fc += '[v][2:a]amix=inputs=2:normalize=0'
fc += ',loudnorm=I=-14:TP=-1.5:LRA=9[a]'
subprocess.run(['ffmpeg', '-v', 'error', '-y'] + inp + ['-filter_complex', fc, '-map', '0:v', '-map', '[a]', '-c:v', 'copy', '-c:a', 'aac', '-b:a', '192k', '-shortest', '-movflags', '+faststart', OUT], check=True)
print('готово:', OUT)
