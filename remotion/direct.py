#!/opt/focus/bin/python
"""5HU photo director (2026-11-29): runs on the VPS before every 5HU render.

    /opt/focus/bin/python direct.py <job.json> <root_dir> <out_job.json>

The script model picks photos by their captions only - it never sees them, so videos opened on web-page
screenshots, posters, magazine pages and logos (owner: "the videos all look the same"). This step looks at
every candidate photo (the scene photos + the rest of the story's photo pool) with Claude vision and:
  1. throws out screenshots, posters, logos, collages, photos full of text and blurry shots;
  2. gives every scene its best matching photo + up to 2 extra photos of the same subject, so the render can
     cut on the beat (~every 0.9 s) instead of zooming into one still for 3 s;
  3. picks the hero (the piece itself, sharp, striking) for frame 0;
  4. if /root/stack/hero_5hu exists: animates the hero with image-to-video (Kling via Higgsfield) -> scene 1 clip.
Every step is optional and fail-safe: on any error the job is written back unchanged (the render must never stop).
Keys live in /root/.config/5hu (root-only, made by engine/setup_director.sh) and are never printed.
"""
import base64, concurrent.futures as cf, json, os, random, re, shutil, string, subprocess, sys, time, urllib.error, urllib.request

import cv2
import numpy as np

UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36'
CFG = '/root/.config/5hu'
LOG = '/root/shared/5hu_director.jsonl'
PUBLIC = '/root/shared/public'
PUBLIC_URL = 'https://n8n.visualforma.cloud/m'
HERO_FLAG = '/root/stack/hero_5hu'
I2V_URL = 'https://platform.higgsfield.ai/kling-video/v2.5-turbo/pro/image-to-video'
MODEL = 'claude-sonnet-4-6'
BAD_KINDS = {'screenshot', 'poster', 'logo', 'collage', 'other'}
MOTION_KINDS = {'look', 'runway', 'detail', 'product', 'campaign', 'backstage'}

t0 = time.time()
note = {'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}


def say(*a):
    print('[director]', *a, file=sys.stderr, flush=True)


def secret(name):
    try:
        return open(os.path.join(CFG, name)).read().strip()
    except Exception:
        return ''


def load(path):
    img = cv2.imread(path, cv2.IMREAD_COLOR)
    return img


def dhash(img):
    g = cv2.cvtColor(cv2.resize(img, (9, 8), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    return (g[:, 1:] > g[:, :-1]).flatten()


def download(url, dst):
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'image/avif,image/webp,image/png,image/jpeg,*/*'})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = r.read(25_000_000)
    arr = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if arr is None or min(arr.shape[:2]) < 500:
        return None
    cv2.imwrite(dst, arr, [cv2.IMWRITE_JPEG_QUALITY, 92])
    return dst


def thumb_b64(img, side=640):
    sc = side / max(img.shape[:2])
    if sc < 1:
        img = cv2.resize(img, (int(img.shape[1] * sc), int(img.shape[0] * sc)), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode('.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, 80])
    return base64.b64encode(buf.tobytes()).decode()


def claude(content, max_tokens=3000):
    key = secret('anthropic.key')
    if not key:
        raise RuntimeError('no anthropic key')
    body = json.dumps({'model': MODEL, 'max_tokens': max_tokens, 'messages': [{'role': 'user', 'content': content}]}).encode()
    req = urllib.request.Request('https://api.anthropic.com/v1/messages', data=body, method='POST',
                                 headers={'x-api-key': key, 'anthropic-version': '2023-06-01', 'content-type': 'application/json'})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                d = json.load(r)
            return ''.join(b.get('text', '') for b in d.get('content', []) if b.get('type') == 'text')
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 529) and attempt < 2:
                time.sleep(4 * (attempt + 1)); continue
            raise RuntimeError('anthropic HTTP %s' % e.code)
    raise RuntimeError('anthropic retries exhausted')


def parse_json(txt):
    s = txt[txt.find('{'): txt.rfind('}') + 1]
    return json.loads(s)


def crop916(img, fx=0.5, fy=0.4):
    h, w = img.shape[:2]
    if w / h > 9 / 16:
        cw = int(h * 9 / 16); x = int(min(max(fx * w - cw / 2, 0), w - cw)); img = img[:, x:x + cw]
    else:
        ch = int(w * 16 / 9); y = int(min(max(fy * h - ch / 2, 0), h - ch)); img = img[y:y + ch, :]
    return cv2.resize(img, (1080, 1920), interpolation=cv2.INTER_LANCZOS4 if img.shape[1] < 1080 else cv2.INTER_AREA)


def focus_of(path):
    try:
        out = subprocess.run(['/opt/focus/bin/python', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'focus.py'), path],
                             capture_output=True, text=True, timeout=30).stdout
        f = json.loads(out or '{}').get(path) or {}
        return f.get('x', 0.5), f.get('y', 0.4)
    except Exception:
        return 0.5, 0.4


def animate(hero_path, kind, stamp, assets):
    """image-to-video for the opening shot; returns the clip path relative to root or None"""
    auth = secret('higgsfield.auth')
    if not auth:
        raise RuntimeError('no higgsfield key')
    img = load(hero_path)
    fx, fy = focus_of(hero_path)
    frame = crop916(img, fx, fy)
    tok = ''.join(random.choice(string.ascii_lowercase + string.digits) for _ in range(24))
    pdir = os.path.join(PUBLIC, tok)
    os.makedirs(pdir, exist_ok=True)
    cv2.imwrite(os.path.join(pdir, 'hero.jpg'), frame, [cv2.IMWRITE_JPEG_QUALITY, 92])
    try:
        # camera motion only: these are real people and real pieces - the AI must not invent a pose or change the garment
        if kind in ('detail', 'product'):
            prompt = ('Slow cinematic macro camera glide across the piece, soft studio light sweeping over the material. The piece itself stays '
                      'perfectly still and unchanged: same shape, colours and details as in the photo. No text, no new objects, no morphing.')
        else:
            prompt = ('Slow cinematic camera push-in with subtle parallax and a soft light flicker, like a fashion film. The people and the clothes stay '
                      'still and unchanged: same pose, face, colours and details as in the photo. No text, no new people or objects, no morphing.')
        body = json.dumps({'prompt': prompt, 'image_url': PUBLIC_URL + '/' + tok + '/hero.jpg', 'duration': 5}).encode()
        req = urllib.request.Request(I2V_URL, data=body, method='POST',
                                     headers={'Authorization': auth, 'Accept': 'application/json', 'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                sub = json.load(r)
        except urllib.error.HTTPError as e:
            raise RuntimeError('i2v HTTP %s %s' % (e.code, e.read(200).decode('utf8', 'replace')))
        st_url = sub.get('status_url')
        note['i2v_request'] = sub.get('request_id')
        if not st_url:
            raise RuntimeError('no status_url: %s' % str(sub)[:200])
        deadline = time.time() + 330
        while time.time() < deadline:
            time.sleep(6)
            q = urllib.request.Request(st_url, headers={'Authorization': auth, 'Accept': 'application/json'})
            with urllib.request.urlopen(q, timeout=30) as r:
                st = json.load(r)
            s = st.get('status')
            if s == 'completed':
                vurl = (st.get('video') or {}).get('url')
                if not vurl:
                    raise RuntimeError('completed without video url')
                rel = 'assets/5hu_hero_%s.mp4' % stamp
                dst = os.path.join(os.path.dirname(assets), rel)
                with urllib.request.urlopen(urllib.request.Request(vurl, headers={'User-Agent': UA}), timeout=120) as r, open(dst, 'wb') as f:
                    shutil.copyfileobj(r, f)
                dur = float(subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', dst],
                                           capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL).stdout.strip() or 0)
                if dur < 2:
                    raise RuntimeError('clip too short %.1f' % dur)
                note['i2v_sec'] = round(time.time() - t_i2v, 1)
                return rel, dur
            if s in ('failed', 'nsfw', 'canceled'):
                raise RuntimeError('i2v ' + s)
        raise RuntimeError('i2v timeout')
    finally:
        shutil.rmtree(pdir, ignore_errors=True)


job_path, root, out_path = sys.argv[1:4]
job = json.load(open(job_path))
try:
    stamp = re.search(r'(\d{13})', job.get('voice', '')).group(1)
except Exception:
    stamp = str(int(time.time() * 1000))
note['job'] = stamp
note['episode'] = job.get('episode')
assets = os.path.join(root, 'assets')
scenes = job.get('scenes') or []

try:
    # ---- 1. candidates: the scene photos (real or AI) + the rest of the story's photo pool
    key = lambda u: re.sub(r'/(w_|h_|c_)[^/]*/', '/', str(u or '').split('?')[0])
    cands = []
    for i, s in enumerate(scenes):
        p = os.path.join(root, s.get('image', ''))
        if s.get('image') and os.path.exists(p):
            cands.append({'path': s['image'], 'url': s.get('photo_url', ''), 'site': s.get('credit', ''), 'ai': not s.get('real'), 'scene': i})
    used = {key(c['url']) for c in cands if c['url']}
    pool = [p for p in (job.get('photo_pool') or []) if p.get('url') and key(p['url']) not in used][:14]
    def grab(k_p):
        k, p = k_p
        rel = 'assets/5hu_pool_%s_%02d.jpg' % (stamp, k)
        try:
            return (p, rel) if download(p['url'], os.path.join(root, rel)) else None
        except Exception:
            return None
    with cf.ThreadPoolExecutor(6) as ex:
        for got in ex.map(grab, list(enumerate(pool))):
            if got:
                p, rel = got
                cands.append({'path': rel, 'url': p['url'], 'site': p.get('site') or '', 'ai': False, 'scene': None, 'alt': p.get('alt', '')})
    note['pool'] = len(pool)
    # drop near-duplicates (same photo, different size): keep the bigger one
    imgs = {}
    for c in cands:
        im = load(os.path.join(root, c['path']))
        if im is not None:
            imgs[c['path']] = im
    cands = [c for c in cands if c['path'] in imgs]
    uniq = []
    for c in sorted(cands, key=lambda c: -imgs[c['path']].size):
        h = dhash(imgs[c['path']])
        if any(int(np.count_nonzero(h != u['_h'])) <= 6 for u in uniq):
            continue
        c['_h'] = h
        uniq.append(c)
    order = {id(c): k for k, c in enumerate(cands)}
    cands = sorted(uniq, key=lambda c: (c['scene'] is None, c['scene'] if c['scene'] is not None else 0, order[id(c)]))[:18]
    note['cands'] = len(cands)
    if not cands:
        raise RuntimeError('no candidates')

    # ---- 2. Claude looks at every photo and builds the edit
    lines = []
    for i, s in enumerate(scenes):
        lines.append('%d. voice: "%s"  | on screen: "%s"' % (i + 1, s.get('vo_segment', ''), s.get('on_screen_text', '')))
    title = (job.get('story') or {}).get('title') or job.get('voiceover', '')[:120]
    content = [{'type': 'text', 'text':
        'You are the photo editor of 5HU, a fast vertical (9:16) fashion video channel about new designers and new designer pieces.\n'
        'STORY: %s\nSCRIPT SCENES (in order):\n%s\n\nHere are %d candidate photos.' % (title, '\n'.join(lines), len(cands))}]
    for n, c in enumerate(cands, 1):
        content.append({'type': 'text', 'text': 'Photo %d%s' % (n, (' (caption: %s)' % c['alt'][:100]) if c.get('alt') else '')})
        content.append({'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/jpeg', 'data': thumb_b64(imgs[c['path']])}})
    content.append({'type': 'text', 'text':
        'Rate every photo, then build the edit.\n'
        'For each photo: "n"; "kind" = look (an outfit worn by a person) | runway | detail (close-up of a garment, shoe, bag or jewellery) | '
        'product (the piece alone) | campaign | portrait (a person, outfit not the point) | backstage | place | screenshot (web page, app, phone screen) | '
        'poster (flyer, magazine page or cover, graphic with words) | logo | collage (several photos in one) | other; '
        '"text" = none | little | lots (any readable printed words, brand names or graphics on the image count; only a tiny watermark or a logo stitched on the garment is none); "ai" = true if it looks AI-generated; '
        '"person" = true if a person (face or body) is visible; "sharp" 1-5; "striking" 1-5 (would it stop a fashion person scrolling?); "shows" = max 8 words.\n'
        'RULES: never use screenshot, poster, logo, collage or other, a photo with any text, or sharp <= 2. '
        'Prefer real photos; use AI-looking images only when no usable real photo is left for that scene.\n'
        '"hero" = the single best FIRST frame: the piece itself (worn or close-up), sharp, striking, no text, still works cropped to a tall vertical frame. 0 if none.\n'
        '"scenes" = for each script scene in order, a list of 1-3 photo numbers: first the main photo that matches that sentence '
        '(the designer as a person when the sentence introduces them; the pieces / looks when it describes the collection), then up to 2 more photos '
        'of the same subject for quick cuts. Scene 1 starts with the hero. Use each photo at most once in the whole video. '
        'Give [] for a scene when no usable photo fits it.\n'
        'Output ONLY JSON: {"photos":[{"n":1,"kind":"look","text":"none","ai":false,"person":true,"sharp":4,"striking":4,"shows":"..."}],"hero":1,"scenes":[[1,5],[2],[3,6,7],[4],[8]]}'})
    res = parse_json(claude(content))
    info = {int(p.get('n', 0)): p for p in res.get('photos', []) if isinstance(p, dict)}

    def ok(n):
        p = info.get(n) or {}
        # any readable printed words count (Nº25 test: a product shot with a huge brand word got through as 'little')
        return (1 <= n <= len(cands) and p.get('kind') not in BAD_KINDS and p.get('text') == 'none' and int(p.get('sharp') or 0) >= 3)

    def good_real(n):
        return ok(n) and not cands[n - 1]['ai'] and not (info.get(n) or {}).get('ai')

    note['rejected'] = [{'n': n, 'kind': p.get('kind'), 'text': p.get('text'), 'shows': p.get('shows')} for n, p in info.items() if not ok(n)]
    hero = int(res.get('hero') or 0)
    plan = res.get('scenes') or []
    taken = set()
    changes = []
    own_of = {c['scene']: k for k, c in enumerate(cands, 1) if c['scene'] is not None}
    later = lambda i: {own_of[j] for j in own_of if j > i}
    def score(n):
        p = info.get(n) or {}
        return (good_real(n), int(p.get('striking') or 0) * 2 + int(p.get('sharp') or 0))
    for i, s in enumerate(scenes):
        want = [int(x) for x in (plan[i] if i < len(plan) and isinstance(plan[i], list) else []) if str(x).isdigit()]
        if i == 0 and hero and ok(hero) and hero not in want:
            want = [hero] + want
        want = [n for n in want if ok(n) and n not in taken]
        own = own_of.get(i, 0)
        if not want:
            if own and ok(own) and own not in taken:
                taken.add(own)
                s['kind'] = (info.get(own) or {}).get('kind', '')
                continue
            if own or not s.get('image'):
                # the scene's own photo is bad (or already used): best unused photo that no later scene owns
                spare = sorted((n for n in info if ok(n) and n not in taken and n not in later(i)), key=score, reverse=True)
                want = spare[:1]
                if not want:
                    # thin pool: reuse a good photo (re-framed differently) rather than show a logo / flyer / the same shot twice in a row
                    prev = scenes[i - 1].get('image') if i else None
                    again = sorted((n for n in info if ok(n) and cands[n - 1]['path'] != prev), key=score, reverse=True)
                    if again:
                        n = again[(i * 7) % len(again)] if len(again) > 1 else again[0]
                        c = cands[n - 1]
                        if c['path'] != s.get('image'):
                            changes.append({'scene': i + 1, 'from': os.path.basename(s.get('image', '')), 'to': os.path.basename(c['path']), 'shows': 'reuse'})
                        s['image'] = c['path']; s['real'] = not c['ai'] and not (info.get(n) or {}).get('ai'); s['credit'] = c['site'] if s['real'] else ''
                        s['kind'] = (info.get(n) or {}).get('kind', '')
                    continue
        if not want:
            continue
        main = cands[want[0] - 1]
        taken.update(want[:3])
        if main['path'] != s.get('image'):
            changes.append({'scene': i + 1, 'from': os.path.basename(s.get('image', '')), 'to': os.path.basename(main['path']),
                            'shows': (info.get(want[0]) or {}).get('shows', '')})
            s['image'] = main['path']
            s['real'] = not main['ai'] and not (info.get(want[0]) or {}).get('ai')
            s['credit'] = main['site'] if s['real'] else ''
        s['kind'] = (info.get(want[0]) or {}).get('kind', '')
        cuts = []
        for n in want[1:3]:
            c = cands[n - 1]
            cuts.append({'image': c['path'], 'real': not c['ai'] and not (info.get(n) or {}).get('ai'), 'credit': c['site']})
        if cuts:
            s['cuts'] = cuts
    note['changes'] = changes
    note['cuts'] = sum(len(s.get('cuts') or []) for s in scenes)
    note['hero'] = (info.get(hero) or {}).get('shows', '') if hero else ''

    # ---- 3. animated opening shot (image-to-video), only for a real, striking hero
    hp = info.get(hero) or {}
    if (os.path.exists(HERO_FLAG) and scenes and hero and ok(hero) and cands[hero - 1]['path'] == scenes[0].get('image')
            and hp.get('kind') in MOTION_KINDS and hp.get('text') == 'none' and int(hp.get('striking') or 0) >= 4
            and hp.get('person') is False):   # pieces only: no AI motion on real people's likeness (producer rule)
        try:
            h_img = imgs[cands[hero - 1]['path']]
            if h_img.shape[1] / h_img.shape[0] <= 0.9:    # portrait-ish photos only: a 9:16 crop of a wide shot loses the look
                t_i2v = time.time()
                rel, dur = animate(os.path.join(root, cands[hero - 1]['path']), hp.get('kind'), stamp, assets)
                scenes[0]['clip'] = rel
                scenes[0]['clip_sec'] = round(dur, 2)
                note['clip'] = True
            else:
                note['clip'] = 'skip: wide hero'
        except Exception as e:
            note['clip'] = 'fail: ' + str(e)[:160]
            if re.search(r'40[23]|credit|balance|insufficient', str(e), re.I):
                open('/root/shared/5hu_alert.txt', 'w').write('⚠️ 5HU: the animated opening shot failed (%s). Higgsfield API credits may need a top-up; videos still post with a still photo.' % str(e)[:80])
    else:
        note['clip'] = 'off' if not os.path.exists(HERO_FLAG) else 'skip: hero %s%s' % (hp.get('kind') or 'none', ' with person' if hp.get('person') else '')
    job['directed'] = True
except Exception as e:
    note['error'] = str(e)[:200]
    say('fallback, job unchanged:', note['error'])

note['sec'] = round(time.time() - t0, 1)
json.dump(job, open(out_path, 'w'))
try:
    with open(LOG, 'a') as f:
        f.write(json.dumps(note, ensure_ascii=False) + '\n')
except Exception:
    pass
say(json.dumps({k: note.get(k) for k in ('cands', 'changes', 'cuts', 'clip', 'error', 'sec')}, ensure_ascii=False)[:600])
