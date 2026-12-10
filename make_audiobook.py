#!/usr/bin/env python3
"""Make an audiobook from a DRM-free EPUB or text file using the Mac's built-in voices.

Narration is read by a narrator voice, and dialogue is read by a voice matched to each
speaking character (male or female where the book makes that clear). Output is one
.m4a file per chapter, plus a single chaptered .m4b audiobook. Nothing needs installing:
it uses only Python and the voices and audio tools that come with macOS.

Usage:
  python3 make_audiobook.py BOOK.epub            make the whole audiobook
  python3 make_audiobook.py BOOK.epub --sample   make a short sample of the first dialogue scene
  python3 make_audiobook.py BOOK.epub --cast     only list the cast and the voices chosen
Options: --rate WORDS_PER_MINUTE   --workers N   --out FOLDER
The cast is saved as cast.json in the output folder. Edit it and run again to change
voices; chapters made with the old cast are remade automatically.
"""
import argparse, concurrent.futures as cf, hashlib, json, os, posixpath, re, shutil, subprocess, sys, tempfile, wave, zipfile
from html.parser import HTMLParser
from urllib.parse import unquote
from xml.etree import ElementTree as ET

# ---------------------------------------------------------------- reading books
BLOCK = set('p h1 h2 h3 h4 h5 h6 li blockquote pre dt dd div td th tr table ul ol dl section article aside header footer figure figcaption nav main body hr br'.split())

def clean(t):
    return re.sub(r'\s+', ' ', t).strip()

class Blocks(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.buf, self.skip, self.head = [], [], 0, 0
    def flush(self):
        t = clean(''.join(self.buf)); self.buf = []
        if t: self.out.append((t, self.head > 0))
    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style', 'head', 'title'): self.skip += 1
        elif tag == 'br': self.buf.append(' ')
        elif tag in BLOCK:
            self.flush()
            if tag in ('h1', 'h2', 'h3'): self.head += 1
    def handle_endtag(self, tag):
        if tag in ('script', 'style', 'head', 'title'): self.skip = max(0, self.skip - 1)
        elif tag in BLOCK:
            self.flush()
            if tag in ('h1', 'h2', 'h3'): self.head = max(0, self.head - 1)
    def handle_data(self, d):
        if not self.skip: self.buf.append(d)

def html_blocks(text):
    p = Blocks(); p.feed(text); p.close(); p.flush(); return p.out

def rel(base, href):
    return posixpath.normpath(posixpath.join(posixpath.dirname(base), unquote(href.split('#')[0])))

SKIP = re.compile(r'^(table of contents|contents|copyright( page)?|also by .*|cover|title page|newsletters?|about the publisher)$', re.I)

def read_epub(path):
    z = zipfile.ZipFile(path)
    names = {n.lower(): n for n in z.namelist()}
    def read(n):
        k = names.get(n.lower())
        return z.read(k) if k else None
    enc = read('META-INF/encryption.xml')
    if enc and b'EncryptedData' in enc and not re.search(rb'fonts?/', enc, re.I):
        sys.exit('This EPUB is copy-protected (DRM), so it cannot be made into an audiobook.')
    cont = ET.fromstring(read('META-INF/container.xml'))
    opf_path = cont.find('.//{*}rootfile').get('full-path')
    opf = ET.fromstring(read(opf_path))
    meta = lambda t: clean(''.join(opf.find('.//{*}' + t).itertext())) if opf.find('.//{*}' + t) is not None else ''
    man = {}
    for it in opf.iter('{http://www.idpf.org/2007/opf}item'):
        man[it.get('id')] = dict(href=rel(opf_path, it.get('href')), type=it.get('media-type', ''), props=it.get('properties', ''))
    toc = {}
    nav = next((m for m in man.values() if re.search(r'\bnav\b', m['props'])), None)
    spine = opf.find('.//{*}spine')
    if nav:
        # EPUB 3 navigation document
        txt = (read(nav['href']) or b'').decode('utf-8', 'replace')
        for m in re.finditer(r'<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', txt, re.S):
            k = rel(nav['href'], m.group(1)); lab = clean(re.sub('<[^>]+>', '', m.group(2)))
            toc.setdefault(k, lab)
    elif spine is not None and spine.get('toc') in man:
        ncx_path = man[spine.get('toc')]['href']
        ncx = ET.fromstring(read(ncx_path))
        def walk(el, pre):
            for np in el.findall('{*}navPoint'):
                lab = clean(''.join(np.find('.//{*}text').itertext()))
                full = pre + ' · ' + lab if pre else lab
                src = np.find('{*}content').get('src')
                toc.setdefault(rel(ncx_path, src), full)
                walk(np, full)
        nm = ncx.find('.//{*}navMap')
        if nm is not None: walk(nm, '')
    sections = []
    for i, ir in enumerate(opf.iter('{http://www.idpf.org/2007/opf}itemref'), 1):
        if ir.get('linear') == 'no': continue
        m = man.get(ir.get('idref'))
        if not m or not re.search('html|xml', m['type']): continue
        items = html_blocks((read(m['href']) or b'').decode('utf-8', 'replace'))
        if not items: continue
        h = next((t for t, isH in items if isH), None)
        title = toc.get(m['href']) or (h if h and len(h) < 90 else 'Section %d' % i)
        if SKIP.search(title) or re.search(r'(^|/)(toc|copyright|cover|titlepage|adcard)[^/]*$', m['href'], re.I): continue
        sections.append(dict(title=title, paras=[t for t, _ in items]))
    cover = None
    cid = next((x.get('content') for x in opf.iter('{http://www.idpf.org/2007/opf}meta') if x.get('name') == 'cover'), None)
    cm = man.get(cid) or next((m for m in man.values() if 'cover-image' in m['props']), None)
    if cm and cm['type'].startswith('image/'): cover = (read(cm['href']), cm['type'])
    return dict(title=meta('title'), author=meta('creator'), sections=sections, cover=cover)

def read_text(path):
    txt = open(path, encoding='utf-8', errors='replace').read().replace('\r\n', '\n')
    md = path.lower().endswith(('.md', '.markdown'))
    ps = re.split(r'\n\s*\n', txt)
    if len(ps) < 3: ps = txt.split('\n')
    secs, cur = [], None
    for p in ps:
        h = md and re.match(r'\s*#{1,3}\s', p)
        if md: p = re.sub(r'!?\[([^\]]*)\]\([^)]*\)', r'\1', re.sub(r'^\s*#+\s*', '', p, flags=re.M)).replace('*', '').replace('_', '')
        t = clean(p)
        if not t: continue
        if not md: h = len(t) < 80 and re.match(r'(chapter|part|book|prologue|epilogue|introduction)\b', t, re.I)
        if h or cur is None:
            cur = dict(title=t if h else 'Beginning', paras=[]); secs.append(cur)
        cur['paras'].append(t)
    out = []
    for s in secs:
        if len(s['paras']) > 120:
            for i in range(0, len(s['paras']), 80):
                out.append(dict(title='%s, part %d' % (s['title'], i // 80 + 1), paras=s['paras'][i:i + 80]))
        else: out.append(s)
    return dict(title=os.path.splitext(os.path.basename(path))[0], author='', sections=out, cover=None)

# ---------------------------------------------------------------- who is speaking
VERB = 'said|says|asked|asks|replied|whispered|shouted|yelled|cried|called|answered|muttered|added|continued|told|snapped|growled|laughed|began|insisted|demanded|murmured|screamed|hissed|sighed|explained|declared|offered|repeated|pleaded|warned|roared|barked|groaned|mumbled|joked|agreed|interrupted'
NOTNAME = set('He She They I It We You His Her Their The A An Then But And So As When While This That There Here One Someone Everyone Nobody Somebody Another Yes No Oh God Lord Sir Madam Mister Some Nothing Everything Something Blood Wings Ghost Greek Messiah Romans Jews Roman Jew What Why How Who Now Still Again Finally Instead'.split())
RE_AFTER = re.compile(r'^[\s,.!?—-]{0,4}(?:(?:' + VERB + r')\s+([A-Z][a-z]+)|([A-Z][a-z]+)(?:\s[A-Z][a-z]+)?\s+(?:' + VERB + r')\b)')
RE_BEFORE = re.compile(r'([A-Z][a-z]+)\s+(?:' + VERB + r')\b[^.!?“"]{0,40}$')
RE_PRON = re.compile(r'^[\s,.!?—-]{0,4}(?:(he|she)\s+(?:' + VERB + r')|(?:' + VERB + r')\s+(he|she))\b', re.I)
RE_SUBJ = re.compile(r'\b([A-Z][a-z]{2,})\s+(?:[a-z]+ed|was|had|looked|turned|felt|knew|saw|thought|took|stood|ran|came|went|smiled|nodded|shook|let|put|got|made|began|could|would)\b')
RE_PLACE = re.compile(r'^(in|to|from|of|at|into|toward|towards|across|near|outside|inside|through|the|over|around|leave|left|reach|reached)$', re.I)

def split_q(t):
    parts, last = [], 0
    for m in re.finditer(r'“[^”]*”?|"[^"]*"', t):
        if m.start() > last: parts.append(dict(q=False, t=t[last:m.start()]))
        parts.append(dict(q=True, t=m.group(0))); last = m.end()
    if last < len(t): parts.append(dict(q=False, t=t[last:]))
    return parts

def speaker_in(parts):
    for i, x in enumerate(parts):
        if not x['q']: continue
        n = None
        if i + 1 < len(parts) and not parts[i + 1]['q']:
            a = RE_AFTER.match(parts[i + 1]['t'][:90])
            if a: n = a.group(1) or a.group(2)
        if not n and i > 0 and not parts[i - 1]['q']:
            b = RE_BEFORE.search(parts[i - 1]['t'][-90:])
            if b: n = b.group(1)
        if n and n not in NOTNAME: return n
    return None

class Cast:
    def __init__(self, sections):
        allp = [p for s in sections for p in s['paras']]
        cnt, sub, gen, occ, place = {}, {}, {}, {}, {}
        for p in allp:
            n = speaker_in(split_q(p))
            if n: cnt[n] = cnt.get(n, 0) + 1
            for m in RE_SUBJ.finditer(p):
                if m.group(1) not in NOTNAME: sub[m.group(1)] = sub.get(m.group(1), 0) + 1
        known = set(cnt) | {n for n, c in sub.items() if c >= 3}
        for p in allp:
            for m in re.finditer(r'(\b\w+\s+)?\b([A-Z][a-z]+)\b', p):
                n = m.group(2)
                if n not in known: continue
                occ[n] = occ.get(n, 0) + 1
                prev = (m.group(1) or '').strip()
                if prev and (RE_PLACE.match(prev) or (prev[0].isupper() and prev not in known)): place[n] = place.get(n, 0) + 1
                pr = re.search(r'\b(he|his|him|she|her|hers)\b', p[m.end():m.end() + 80], re.I)
                if pr:
                    g = gen.setdefault(n, {'m': 0, 'f': 0})
                    g['m' if pr.group(1).lower() in ('he', 'his', 'him') else 'f'] += 1
        self.gender = {}
        for n, g in gen.items():
            self.gender[n] = 'm' if g['m'] >= 3 and g['m'] > g['f'] * 2 else 'f' if g['f'] >= 3 and g['f'] > g['m'] * 2 else ''
        self.known = {n for n in known if n not in NOTNAME and place.get(n, 0) / occ.get(n, 1) < 0.3 and (self.gender.get(n) or cnt.get(n, 0) >= 6)}
        self.lines = {}
        self.reset()

    def reset(self):
        self.c = dict(last=None, prev=None, recent=[])

    def seen(self, n):
        self.c['recent'] = ([n] + [x for x in self.c['recent'] if x != n])[:8]

    def who(self, t):
        c, parts = self.c, split_q(t)
        for i, x in enumerate(parts):
            if not x['q']: continue
            nx = parts[i + 1]['t'][:90] if i + 1 < len(parts) and not parts[i + 1]['q'] else ''
            pv = parts[i - 1]['t'][-90:] if i > 0 and not parts[i - 1]['q'] else ''
            x['sp'] = bool(re.search('[A-Za-z]', x['t'])) and (i == 0 or len(x['t'].split()) >= 4 or bool(RE_AFTER.match(nx)) or bool(RE_PRON.match(nx)) or bool(RE_BEFORE.search(pv)))
        ment = [m.group(0) for x in parts if not x['q'] for m in re.finditer(r'\b[A-Z][a-z]+\b', x['t']) if m.group(0) in self.known]
        if not any(x.get('sp') for x in parts):
            for n in ment: self.seen(n)
            if len(t) > 400: c['last'] = c['prev'] = None
            return parts, None
        who = speaker_in(parts)
        if who and who not in self.known: who = None
        if not who:
            g = None
            for i, x in enumerate(parts):
                if x.get('sp') and not g and i + 1 < len(parts):
                    m = RE_PRON.match(parts[i + 1]['t'][:60])
                    if m: g = 'm' if (m.group(1) or m.group(2)).lower() == 'he' else 'f'
            voc = {m.group(0) for x in parts if x.get('sp') for m in re.finditer(r'\b[A-Z][a-z]+\b', x['t'])}
            pool = [n for n in ment if n not in c['recent']] + c['recent']
            pool = [n for n in pool if n not in voc]
            if g:
                who = next((n for n in pool if self.gender.get(n) == g), None) or next((n for n in pool if not self.gender.get(n) and n != c['last']), None)
            if not who:
                who = (c['prev'] if c['prev'] and c['prev'] != c['last'] and c['prev'] not in voc else None) or next((n for n in pool if n != c['last']), None) or '(Unknown)'
        for n in ment: self.seen(n)
        if who != '(Unknown)': self.seen(who)
        if who != c['last']: c['prev'], c['last'] = c['last'], who
        return parts, who

# ---------------------------------------------------------------- Mac voices
NOVELTY = set('Albert,Bad News,Bahh,Bells,Boing,Bubbles,Cellos,Good News,Jester,Organ,Superstar,Trinoids,Whisper,Wobble,Zarvox,Junior,Ralph,Kathy,Fred,Grandma,Grandpa,Rocko,Sandy,Shelley,Eddy,Flo,Reed,Hysterical'.split(','))
FEMALE = set('Ava Allison Samantha Susan Zoe Victoria Karen Moira Tessa Serena Kate Fiona Veena Nicky Joelle Noelle Martha Catherine Isha Vicki Princess Agnes Stephanie Sangeeta Matilda Kathy Sandy Shelley Grandma Flo'.split())
MALE = set('Alex Daniel Evan Nathan Tom Aaron Oliver Rishi Arthur Lee Gordon Jamie Bruce Fred Ralph Junior Albert Eddy Reed Rocko Grandpa Malcolm Oskar'.split())

def mac_voices():
    try: out = subprocess.run(['say', '-v', '?'], capture_output=True, text=True, check=True).stdout
    except Exception: sys.exit('This tool needs a Mac (it uses the built-in "say" command).')
    vs = []
    for line in out.splitlines():
        m = re.match(r'^(.+?)\s+([a-z]{2,3}[_-][A-Za-z0-9]+)\s+#', line)
        if not m or not m.group(2).lower().startswith('en'): continue
        name = m.group(1).strip(); base = re.sub(r'\s*\(.*\)$', '', name)
        if base in NOVELTY: continue
        q = 3 if 'Premium' in name else 2 if 'Enhanced' in name else 1
        if base in ('Samantha', 'Alex', 'Daniel', 'Karen', 'Moira', 'Tessa', 'Rishi') and q == 1: q = 1.5
        g = 'f' if base in FEMALE else 'm' if base in MALE else ''
        vs.append(dict(name=name, q=q, g=g, us=m.group(2) in ('en_US', 'en-US')))
    vs.sort(key=lambda v: (-v['q'], not v['us'], v['name']))
    return vs

def build_cast(book, cast, voices, path):
    saved = json.load(open(path)) if os.path.exists(path) else {}
    names = {v['name'] for v in voices}
    narrator = saved.get('narrator') if saved.get('narrator') in names else voices[0]['name']
    counts = {}
    cast.reset()
    for s in book['sections']:
        for p in s['paras']:
            _, w = cast.who(p)
            if w: counts[w] = counts.get(w, 0) + 1
    chars = dict(saved.get('characters', {}))
    pools = {g: [v['name'] for v in voices if v['g'] == g and v['name'] != narrator] for g in ('m', 'f', '')}
    anyv = [v['name'] for v in voices if v['name'] != narrator] or [narrator]
    used = {'m': 0, 'f': 0, '': 0}
    for n in sorted(counts, key=lambda n: -counts[n]):
        if chars.get(n) in names: continue
        g = '' if n == '(Unknown)' else cast.gender.get(n, '')
        pool = pools[g] or pools['m' if used['m'] <= used['f'] else 'f'] or anyv
        chars[n] = pool[used[g] % len(pool)]; used[g] += 1
    data = dict(narrator=narrator, characters=chars, lines_of_dialogue=counts,
                note='Change any voice name to another one from the "available_voices" list, save, and run the tool again.',
                available_voices=[v['name'] for v in voices])
    json.dump(data, open(path, 'w'), indent=2, ensure_ascii=False)
    return narrator, chars

# ---------------------------------------------------------------- making audio
RATE = 22050

def safe(s):
    return re.sub(r'[^\w .-]+', ' ', s).strip()[:70] or 'Section'

def runs_for(paras, cast, narrator, chars):
    """Group text into runs of one voice. Paragraph breaks inside a run become short silences."""
    runs = []
    def add(t, v, newpara):
        t = t.replace('[[', '(').strip()
        if not re.search(r'[A-Za-z0-9]', t): return
        if runs and runs[-1][1] == v and len(runs[-1][0]) < 3500:
            runs[-1][0] += (' [[slnc 450]] ' if newpara else ' ') + t
        else: runs.append([t, v, newpara])
    for p in paras:
        parts, who = cast.who(p)
        first = True
        for x in parts:
            v = chars.get(who or '(Unknown)', narrator) if x.get('sp') else narrator
            add(x['t'], v, first); first = False
    return runs

def say(text, voice, rate, out):
    with tempfile.NamedTemporaryFile('w', suffix='.txt', delete=False, encoding='utf-8') as f:
        f.write(text); tf = f.name
    cmd = ['say', '-v', voice, '-f', tf, '-o', out, '--file-format=WAVE', '--data-format=LEI16@%d' % RATE]
    if rate: cmd[1:1] = ['-r', str(rate)]
    try: subprocess.run(cmd, check=True, capture_output=True)
    finally: os.unlink(tf)

def silence(ms):
    return b'\x00\x00' * int(RATE * ms / 1000)

def render(paras, title, cast, narrator, chars, rate, workers, tmp, wav_out):
    cast.reset()
    runs = runs_for([title] + paras if not paras or paras[0] != title else paras, cast, narrator, chars)
    files = [os.path.join(tmp, '%05d.wav' % i) for i in range(len(runs))]
    with cf.ThreadPoolExecutor(workers) as ex:
        list(ex.map(lambda a: say(a[0][0], a[0][1], rate, a[1]), zip(runs, files)))
    frames = 0
    with wave.open(wav_out, 'wb') as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE)
        w.writeframes(silence(600))
        for (t, v, newpara), f in zip(runs, files):
            with wave.open(f, 'rb') as r:
                if r.getframerate() != RATE or r.getnchannels() != 1: raise RuntimeError('Unexpected audio format from the voice ' + v)
                w.writeframes(silence(450 if newpara else 220)); w.writeframes(r.readframes(r.getnframes()))
            os.unlink(f)
        w.writeframes(silence(1200))
        frames = w.getnframes() if hasattr(w, 'getnframes') else 0
    with wave.open(wav_out, 'rb') as r: frames = r.getnframes()
    return frames / RATE


# ---------------------------------------------------------------- joining chapters into one .m4b
# Built-in replacement for ffmpeg: copies the AAC audio from each chapter .m4a into one
# audiobook file and adds an Apple-style chapter track, a Nero chapter list, title, author and cover.
import struct

def _box(t, *parts):
    body = b''.join(parts)
    return struct.pack('>I4s', 8 + len(body), t) + body

def _full(t, ver, flags, *parts):
    return _box(t, struct.pack('>I', (ver << 24) | flags), *parts)

def _children(buf, start, end):
    p = start
    while p + 8 <= end:
        sz, t = struct.unpack('>I4s', buf[p:p + 8]); h = 8
        if sz == 1: sz = struct.unpack('>Q', buf[p + 8:p + 16])[0]; h = 16
        elif sz == 0: sz = end - p
        yield t, p + h, p + sz, p
        p += sz

def _child(buf, start, end, t):
    for tt, a, b, p in _children(buf, start, end):
        if tt == t: return a, b, p
    return None

def _read_m4a(path):
    with open(path, 'rb') as f:
        size = os.fstat(f.fileno()).st_size; p = 0; moov = None
        while p < size:
            f.seek(p); hd = f.read(16); sz, t = struct.unpack('>I4s', hd[:8])
            if sz == 1: sz = struct.unpack('>Q', hd[8:16])[0]
            elif sz == 0: sz = size - p
            if t == b'moov': f.seek(p); moov = f.read(sz); break
            p += sz
    if moov is None: raise RuntimeError('No audio index found in ' + path)
    for t, a, b, _ in _children(moov, 8, len(moov)):
        if t != b'trak': continue
        md = _child(moov, a, b, b'mdia'); hd = _child(moov, md[0], md[1], b'hdlr')
        if moov[hd[0] + 8:hd[0] + 12] != b'soun': continue
        mh = _child(moov, md[0], md[1], b'mdhd'); v = moov[mh[0]]
        ts = struct.unpack('>I', moov[mh[0] + (20 if v == 1 else 12):][:4])[0]
        mi = _child(moov, md[0], md[1], b'minf'); st = _child(moov, mi[0], mi[1], b'stbl')
        g = lambda n: _child(moov, st[0], st[1], n)
        sd = g(b'stsd'); stsd = moov[sd[2]:sd[1]]
        a2, _, _ = g(b'stts'); n = struct.unpack('>I', moov[a2 + 4:a2 + 8])[0]
        stts = [struct.unpack('>II', moov[a2 + 8 + 8 * i:a2 + 16 + 8 * i]) for i in range(n)]
        a3, _, _ = g(b'stsz'); fixed, n = struct.unpack('>II', moov[a3 + 4:a3 + 12])
        sizes = [fixed] * n if fixed else list(struct.unpack('>%dI' % n, moov[a3 + 12:a3 + 12 + 4 * n]))
        a4, _, _ = g(b'stsc'); n = struct.unpack('>I', moov[a4 + 4:a4 + 8])[0]
        stsc = [struct.unpack('>III', moov[a4 + 8 + 12 * i:a4 + 20 + 12 * i]) for i in range(n)]
        co = g(b'stco')
        if co:
            n = struct.unpack('>I', moov[co[0] + 4:co[0] + 8])[0]; offs = struct.unpack('>%dI' % n, moov[co[0] + 8:co[0] + 8 + 4 * n])
        else:
            co = g(b'co64'); n = struct.unpack('>I', moov[co[0] + 4:co[0] + 8])[0]; offs = struct.unpack('>%dQ' % n, moov[co[0] + 8:co[0] + 8 + 8 * n])
        chunks, si = [], 0
        for ci in range(len(offs)):
            k = len(stsc) - 1
            while stsc[k][0] > ci + 1: k -= 1
            cnt = stsc[k][1]; chunks.append((offs[ci], sizes[si:si + cnt])); si += cnt
        return dict(ts=ts, stsd=stsd, stts=stts, chunks=chunks)
    raise RuntimeError('No audio track found in ' + path)

def build_m4b(parts, out, title, author, cover=None):
    """parts: list of (m4a_path, chapter_title). Writes a chaptered .m4b to out."""
    infos = [_read_m4a(p) for p, _ in parts]
    base = infos[0]
    for i in infos[1:]:
        if i['ts'] != base['ts']: raise RuntimeError('Chapter files use different sample rates; cannot join them.')
    stts, sizes, co, stsc_runs, ch_ms = [], [], [], [], []
    tmp = out + '.part'
    with open(tmp, 'wb') as o:
        o.write(_box(b'ftyp', b'M4B ', struct.pack('>I', 0), b'M4B M4A mp42isom'))
        mdat_at = o.tell(); o.write(struct.pack('>I4sQ', 1, b'mdat', 0))
        for (path, _), inf in zip(parts, infos):
            with open(path, 'rb') as f:
                for off, sz in inf['chunks']:
                    f.seek(off); co.append(o.tell()); o.write(f.read(sum(sz))); sizes.extend(sz)
                    if stsc_runs and stsc_runs[-1][1] == len(sz): pass
                    else: stsc_runs.append((len(co), len(sz)))
            for c, d in inf['stts']:
                if stts and stts[-1][1] == d: stts[-1][0] += c
                else: stts.append([c, d])
            ch_ms.append(sum(c * d for c, d in inf['stts']) * 1000.0 / inf['ts'])
        tsamp = sum(c * d for c, d in stts); total_ms = int(round(tsamp * 1000.0 / base['ts']))
        ms = [int(round(x)) for x in ch_ms]; ms[-1] += total_ms - sum(ms)
        txt_off, txt_sz = [], []
        for _, ct in parts:
            b = ct.encode('utf-8')[:1000]; smp = struct.pack('>H', len(b)) + b + b'\x00\x00\x00\x0cencd\x00\x00\x01\x00'
            txt_off.append(o.tell()); txt_sz.append(len(smp)); o.write(smp)
        end = o.tell(); o.seek(mdat_at + 8); o.write(struct.pack('>Q', end - mdat_at)); o.seek(end)
        big = max(co + txt_off) > 0xFFFFFFFF
        def chunk_offsets(lst):
            return _full(b'co64', 0, 0, struct.pack('>I', len(lst)), struct.pack('>%dQ' % len(lst), *lst)) if big else _full(b'stco', 0, 0, struct.pack('>I', len(lst)), struct.pack('>%dI' % len(lst), *lst))
        matrix = struct.pack('>9I', 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)
        def tkhd(tid, flags, dur, vol):
            return _full(b'tkhd', 0, flags, struct.pack('>IIIII', 0, 0, tid, 0, dur), b'\x00' * 8, struct.pack('>hhhh', 0, 0, vol, 0), matrix, struct.pack('>II', 0, 0))
        def mdhd(ts, dur):
            if dur > 0xFFFFFFFF: return _full(b'mdhd', 1, 0, struct.pack('>QQIQ', 0, 0, ts, dur), struct.pack('>HH', 0x55c4, 0))
            return _full(b'mdhd', 0, 0, struct.pack('>IIII', 0, 0, ts, dur), struct.pack('>HH', 0x55c4, 0))
        def hdlr(kind, name):
            return _full(b'hdlr', 0, 0, struct.pack('>I', 0), kind, b'\x00' * 12, name + b'\x00')
        dinf = _box(b'dinf', _full(b'dref', 0, 0, struct.pack('>I', 1), _full(b'url ', 0, 1)))
        a_stbl = _box(b'stbl', base['stsd'],
                      _full(b'stts', 0, 0, struct.pack('>I', len(stts)), b''.join(struct.pack('>II', c, d) for c, d in stts)),
                      _full(b'stsc', 0, 0, struct.pack('>I', len(stsc_runs)), b''.join(struct.pack('>III', fc, n, 1) for fc, n in stsc_runs)),
                      _full(b'stsz', 0, 0, struct.pack('>II', 0, len(sizes)), struct.pack('>%dI' % len(sizes), *sizes)),
                      chunk_offsets(co))
        a_trak = _box(b'trak', tkhd(1, 3, total_ms, 0x0100), _box(b'tref', _box(b'chap', struct.pack('>I', 2))),
                      _box(b'mdia', mdhd(base['ts'], tsamp), hdlr(b'soun', b'SoundHandler'),
                           _box(b'minf', _full(b'smhd', 0, 0, struct.pack('>hh', 0, 0)), dinf, a_stbl)))
        gmhd = bytes.fromhex('0000004c676d686400000018676d696e000000000040800080008000000000000000002c74657874000100000000000000000000000000000001000000000000000000000000000040000000')
        t_stsd = bytes.fromhex('0000005f7374736400000000000000010000004f7465787400000000000000010000000100000000000000000000000000000000000000010000000000000000000d6674616200010001000000001462747274000000000000003500000035')
        t_stbl = _box(b'stbl', t_stsd,
                      _full(b'stts', 0, 0, struct.pack('>I', len(ms)), b''.join(struct.pack('>II', 1, m) for m in ms)),
                      _full(b'stsc', 0, 0, struct.pack('>I', 1), struct.pack('>III', 1, 1, 1)),
                      _full(b'stsz', 0, 0, struct.pack('>II', 0, len(txt_sz)), struct.pack('>%dI' % len(txt_sz), *txt_sz)),
                      chunk_offsets(txt_off))
        t_trak = _box(b'trak', tkhd(2, 2, total_ms, 0),
                      _box(b'mdia', mdhd(1000, total_ms), hdlr(b'text', b'SubtitleHandler'), _box(b'minf', gmhd, dinf, t_stbl)))
        mvhd = _full(b'mvhd', 0, 0, struct.pack('>IIIIIh', 0, 0, 1000, total_ms, 0x10000, 0x0100), b'\x00' * 10, matrix, b'\x00' * 24, struct.pack('>I', 3))
        def tag(t, val, kind=1):
            return _box(t, _box(b'data', struct.pack('>II', kind, 0), val))
        items = [tag(b'\xa9nam', title.encode()), tag(b'\xa9alb', title.encode()), tag(b'\xa9gen', b'Audiobook')]
        if author: items.append(tag(b'\xa9ART', author.encode()))
        if cover: items.append(tag(b'covr', cover[0], 14 if 'png' in cover[1] else 13))
        meta = _full(b'meta', 0, 0, _full(b'hdlr', 0, 0, struct.pack('>I', 0), b'mdir', b'appl', b'\x00' * 9), _box(b'ilst', *items))
        t = 0; chpl = b''
        for (_, ct), m in zip(parts, ms):
            b = ct.encode('utf-8')[:255]; chpl += struct.pack('>QB', t * 10000, len(b)) + b; t += m
        chpl_box = _full(b'chpl', 1, 0, b'\x00' * 4, struct.pack('>B', min(len(parts), 255)), chpl)
        o.write(_box(b'moov', mvhd, a_trak, t_trak, _box(b'udta', meta, chpl_box)))
    os.replace(tmp, out)
    return total_ms / 1000.0

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('book'); ap.add_argument('--out'); ap.add_argument('--rate', type=int, default=0)
    ap.add_argument('--workers', type=int, default=max(2, min(6, (os.cpu_count() or 4) // 2)))
    ap.add_argument('--sample', action='store_true'); ap.add_argument('--cast', action='store_true')
    a = ap.parse_args()
    book = read_epub(a.book) if a.book.lower().endswith('.epub') else read_text(a.book)
    if not book['sections']: sys.exit('No readable text was found in that file.')
    title = book['title'] or os.path.splitext(os.path.basename(a.book))[0]
    out = a.out or os.path.join(os.path.dirname(os.path.abspath(a.book)), safe(title) + ' (audiobook)')
    os.makedirs(out, exist_ok=True)
    voices = mac_voices()
    if not voices: sys.exit('No English voices were found on this Mac.')
    if voices[0]['q'] < 2:
        print('\nTip: these voices will sound robotic. For human-sounding ones, open System Settings > Accessibility >\n'
              'Spoken Content > System Voice > Manage Voices, download a few English voices marked "Premium" or\n'
              '"Enhanced" (for example Ava, Zoe, Evan, Nathan), and run this again.\n')
    cast = Cast(book['sections'])
    narrator, chars = build_cast(book, cast, voices, os.path.join(out, 'cast.json'))
    print('"%s"%s: %d sections' % (title, ' by ' + book['author'] if book['author'] else '', len(book['sections'])))
    print('Narrator: ' + narrator)
    for n, v in list(chars.items())[:20]: print('  %-14s %s' % (n, v))
    if a.cast:
        print('\nCast saved to ' + os.path.join(out, 'cast.json')); return
    if a.sample:
        cast.reset()
        sec = next((s for s in book['sections'] if sum(1 for p in s['paras'] if cast.who(p)[1]) >= 4), book['sections'][0])
        tmp = tempfile.mkdtemp(); wav = os.path.join(tmp, 'sample.wav'); m4a = os.path.join(out, 'Sample.m4a')
        print('\nMaking a sample from "%s"...' % sec['title'])
        render(sec['paras'][:25], sec['title'], cast, narrator, chars, a.rate, a.workers, tmp, wav)
        subprocess.run(['afconvert', '-f', 'm4af', '-d', 'aac', '-b', '64000', wav, m4a], check=True)
        shutil.rmtree(tmp, ignore_errors=True)
        print('Sample saved: ' + m4a); subprocess.run(['open', m4a]); return

    sig = hashlib.md5(json.dumps([narrator, chars, a.rate], sort_keys=True).encode()).hexdigest()
    man_path = os.path.join(out, '.progress.json')
    prog = json.load(open(man_path)) if os.path.exists(man_path) else {}
    tmp = tempfile.mkdtemp(); done = []
    total = len(book['sections'])
    for i, s in enumerate(book['sections'], 1):
        name = '%03d %s.m4a' % (i, safe(s['title']))
        m4a = os.path.join(out, name)
        rec = prog.get(name)
        if os.path.exists(m4a) and rec and rec.get('sig') == sig:
            done.append((m4a, rec['secs'], s['title'])); continue
        print('[%d/%d] %s' % (i, total, s['title']), flush=True)
        wav = os.path.join(tmp, 'chapter.wav')
        secs = render(s['paras'], s['title'], cast, narrator, chars, a.rate, a.workers, tmp, wav)
        subprocess.run(['afconvert', '-f', 'm4af', '-d', 'aac', '-b', '64000', wav, m4a], check=True)
        os.unlink(wav)
        prog[name] = dict(sig=sig, secs=secs); json.dump(prog, open(man_path, 'w'))
        done.append((m4a, secs, s['title']))
    shutil.rmtree(tmp, ignore_errors=True)
    hours = sum(d[1] for d in done) / 3600
    print('\nDone: %d chapter files, about %.1f hours of audio, in\n%s' % (len(done), hours, out))

    m4b = os.path.join(out, safe(title) + '.m4b')
    print('Joining the chapters into one audiobook file...')
    build_m4b([(p, ct) for p, _, ct in done], m4b, title, book['author'], book['cover'])
    print('Audiobook saved: ' + m4b)
    print('To listen on an iPhone, AirDrop the .m4b file to the phone and open it in BookPlayer (free).')

if __name__ == '__main__':
    try: main()
    except KeyboardInterrupt: print('\nStopped. Run it again to pick up where it left off.')
