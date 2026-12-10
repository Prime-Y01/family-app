# -*- coding: utf-8 -*-
"""server：本地 HTTP 服务。客厅 + 锐评房。纯标准库。"""
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# 嵌入式 Python 是隔离模式，需要手动把脚本目录加进 sys.path
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import adapters
import config
import room as room_mod
import reviews
import images as image_mod
import acl as acl_mod
import tasks as tasks_mod

MEMBERS = config.load_members()
SETTINGS = config.load_settings()
gateway = acl_mod.Gateway()
board = tasks_mod.TaskBoard()
review_desk = reviews.ReviewDesk()
image_jobs = image_mod.ImageJobs()


def reload_members():
    """改配置后刷新内存里的成员表与权限网关（不重启服务）。"""
    global MEMBERS, SETTINGS, gateway
    MEMBERS = config.load_members()
    SETTINGS = config.load_settings()
    gateway = acl_mod.Gateway()      # 权限目录、命令开关都可能变了
    return MEMBERS

_MODELS_CACHE = {}      # member id -> {'ts': 抓取时间, 'models': [模型名]}

_ROOMS = {}
_ROOMS_LOCK = threading.Lock()


def get_room(name):
    """按名字取房间（客厅 living / 私聊 dm-<成员id>）。"""
    with _ROOMS_LOCK:
        if name not in _ROOMS:
            _ROOMS[name] = room_mod.Room(name)
        return _ROOMS[name]


living = get_room('living')

JOB = {'running': False, 'label': '', 'pending': []}
PENDING_LOCK = threading.Lock()


def _pending_add(names):
    with PENDING_LOCK:
        JOB['pending'] = list(names)


def _pending_done(name):
    with PENDING_LOCK:
        if name in JOB['pending']:
            JOB['pending'].remove(name)
        left = len(JOB['pending'])
        JOB['label'] = ('还差 %d 位：%s' % (left, '、'.join(JOB['pending']))
                        if left else '收尾')


CTX_BUDGET = 24000      # 上下文总字符预算（超过就从最老的开始丢）
ENTRY_MAX = 6000        # 单条消息最多带入的字符数


def _budget(entries, budget=None):
    if budget is None:
        budget = int(SETTINGS.get('ctx_budget') or CTX_BUDGET)
    entry_max = int(SETTINGS.get('ctx_entry_max') or ENTRY_MAX)
    """从最新往老堆，超预算就丢最老的；返回 (列表, 是否截断)。"""
    out, total = [], 0
    for e in reversed(entries):
        text = (e.get('text') or '')
        if len(text) > entry_max:
            e = dict(e)
            e['text'] = text[:entry_max] + ' …（过长已截断）'
            text = e['text']
        if total + len(text) + 8 > budget and out:
            return list(reversed(out)), True
        out.append(e)
        total += len(text) + 8
    return list(reversed(out)), False


def _context(entries, header='', brief=True):
    entries, cut = _budget(entries)
    lines = []
    for e in entries:
        if e.get('role') == 'link':
            lines.append('[链接内容] ' + (e.get('text') or '').replace('\n', ' '))
            continue
        who = '主人' if e.get('role') == 'human' else e.get('member', '?')
        text = (e.get('text') or '').replace('\n', ' ')
        lines.append('[%s]: %s' % (who, text))
    ctx = '【家庭客厅 · 最近的对话】\n'
    if cut:
        ctx += '（更早的对话已省略）\n'
    ctx += '\n'.join(lines) + '\n\n'
    if header:
        ctx += header + '\n'
    if brief:
        ctx += '现在轮到你发言。第一人称、口语，150 字以内，别复读。'
    else:
        ctx += ('现在轮到你发言。主人问的是需要展开的问题：'
                '把结构讲清楚（可以分点、给步骤、给对比），500–900 字，别复读。')
    return ctx


URL_RE = None


def _extract_urls(text):
    global URL_RE
    if URL_RE is None:
        import re
        URL_RE = re.compile(r'https?://[^\s<>"\'）)】]+')
    return URL_RE.findall(text or '')


def _fetch_links(room, text):
    """把主人消息里的网址抓成文本，放进房间供全员看到。最多 2 个。"""
    urls = _extract_urls(text)[:2]
    for u in urls:
        try:
            info = acl_mod.bilibili_info(u)
            if info is None:
                info = gateway.fetch_url('主人·自动抓取', u)
            room.append({'role': 'link', 'member': '链接',
                         'text': info[:4000], 'tokens': 0, 'url': u})
        except Exception as e:
            room.append({'role': 'link', 'member': '链接',
                         'text': '抓取失败：%s' % str(e)[:120], 'tokens': 0,
                         'url': u})


def _split_csv(v):
    if not v:
        return []
    if isinstance(v, (list, tuple)):
        return [str(x) for x in v]
    return [x.strip() for x in str(v).split(',') if x.strip()]


def _friendly_error(err):
    """把一坨 JSON 错误压成一句话，界面别显示原始报文。"""
    err = err or '未知错误'
    import re
    m = re.search(r'HTTP\s*(\d{3})', err)
    if m:
        code = m.group(1)
        if code.startswith('5'):
            return '通道 %s（上游暂时不可用，稍后重试）' % code
        if code == '401' or code == '403':
            return '鉴权失败（%s）' % code
        if code == '404':
            return '这个分组没有这个模型（404）'
        return '请求失败（%s）' % code
    if 'timeout' in err.lower() or 'timed out' in err.lower():
        return '请求超时'
    return err[:80]


# 需要展开的问题，给更大的输出预算；闲聊维持小预算，省 token
_BIG_WORDS = (
    '方案', '对比', '分析', '教程', '步骤', '计划', '评估', '推荐', '比较',
    '详细', '原理', '总结', '梳理', '为什么', '怎么', '如何', '帮我',
    '设计', '排查', '重构', '写一份', '写个', '值不值', '优缺点',
)


def _needs_detail(entries):
    """看最近一条主人发言，判断要不要展开回答。"""
    for e in reversed(entries or []):
        if e.get('role') != 'human':
            continue
        t = (e.get('text') or '').strip()
        if not t:
            return False
        if len(t) >= 60:
            return True
        return any(k in t for k in _BIG_WORDS)
    return False


def _reply(member, entries, header='', room_name='living', images=None):
    settings = SETTINGS
    t0 = time.time()
    detail = _needs_detail(entries)
    base = config.member_max_tokens(member, settings)
    budget = max(base, 2000) if detail else base
    try:
        res = adapters.chat_tools(
            member,
            _context(entries, header, brief=not detail),
            budget,
            gateway,
            temperature=settings.get('temperature', 0.9),
            memory=config.load_memory_for(member['id'], room_name),
            board=board,
            max_rounds=int(settings.get('max_tool_rounds') or 6),
            images=images,
        )
    finally:
        _pending_done(member['name'])
    elapsed = time.time() - t0
    used = res.get('model_used') or member['model']
    note = ''
    if res.get('fallback_from'):
        note = '%s 挂了，已切到 %s' % (res['fallback_from'], used)
    get_room(room_name).append({
        'role': 'member',
        'member': member['name'],
        'model': used,
        'text': res['text'] if res['ok'] else '（调用失败：%s）' % _friendly_error(res['error']),
        'tokens': res.get('tokens', 0),
        'cache': res.get('cache_hit', 0),
        'ms': round(elapsed, 1),
        'note': note,
        'ok': res['ok'],
        'tools': res.get('events') or [],
    })
    # 记忆：只在真正接上时记录，避免记忆里堆"没接上"
    if res['ok'] and res['text']:
        scope = 'dm' if room_name.startswith('dm-') else 'public'
        config.append_memory(member['id'], '我: ' + res['text'], scope=scope)



# ---------------- 自动检索（替成员先查一遍） ----------------
_ASK_WORDS = ('活动', '福利', '免费', '上线', '发布', '是不是', '真的吗',
              '真假的', '有没有', '什么时候', '请客', '送')
_ENTITY_WORDS = ('千问', '通义', '阿里', 'deepseek', '深度求索', 'claude',
                 'anthropic', 'gpt', 'openai', 'grok', 'xai', 'gemini',
                 '谷歌', '公司', '官方', '产品')


def _maybe_autosearch(room, text, room_name):
    """命中「在问某家公司/产品的事实，且带疑问词」时，搜一次并写入房间。"""
    if not text or len(text) > 140:
        return None
    low = text.lower()
    if not any(w in low for w in _ASK_WORDS):
        return None
    if not any(w in low for w in _ENTITY_WORDS):
        return None
    if not SETTINGS.get('net_enabled'):
        return None
    try:
        res = gateway.web_search('system', text.strip()[:80])
    except Exception:
        return None
    if not res or not isinstance(res, str) or len(res.strip()) < 40:
        return None
    snippet = res.strip()[:1200]
    room.append({'role': 'link', 'member': '自动检索',
                 'url': 'web_search', 'text': snippet,
                 'tokens': 0, 'ok': True})
    return snippet


def job_say(text, member_id, room_name='living', images=None):
    room = get_room(room_name)
    images = images or []
    JOB['running'] = True
    JOB['label'] = '私聊' if room_name.startswith('dm-') else '客厅 · 全员回复'
    try:
        room.append({'role': 'human', 'member': '主人', 'text': text,
                     'tokens': 0, 'images': images})
        _maybe_autosearch(room, text, room_name)
        # 自动抓取消息里的网址（B站走 API 拿标题/简介，其余抓正文）
        if _extract_urls(text):
            _fetch_links(room, text)
        if member_id is None:
            # 全员回复模式下，跳过"只在被点名时说话"的成员（省钱 + 符合人设）
            targets = [m for m in MEMBERS if not m.get('only_when_mentioned')]
        else:
            targets = [m for m in MEMBERS if m['id'] == member_id]
        if not targets:
            targets = list(MEMBERS)  # 兜底：别出现没人回应的情况
        # 记忆：记下主人说了什么（只记给参与者）
        where = '私聊' if room_name.startswith('dm-') else '客厅'
        scope = 'dm' if room_name.startswith('dm-') else 'public'
        for m in targets:
            config.append_memory(m['id'], '%s·主人: %s' % (where, text),
                                 scope=scope)

        # 并行请求：谁先想完谁先冒出来；上下文取同一份快照，保证公平
        snapshot = room.tail(16)
        _pending_add([m['name'] for m in targets])
        JOB['label'] = '还差 %d 位：%s' % (
            len(targets), '、'.join(m['name'] for m in targets))

        def work(item):
            idx, m = item
            try:
                time.sleep(idx * 0.5)   # 错峰：别六发齐射，像人一样稍微错开
                _reply(m, snapshot, room_name=room_name, images=images)
            except Exception as e:
                _pending_done(m['name'])
                room.append({'role': 'member', 'member': m['name'],
                             'text': '（出错：%s）' % str(e)[:120],
                             'tokens': 0, 'ok': False})

        with ThreadPoolExecutor(max_workers=max(1, len(targets))) as pool:
            list(pool.map(work, list(enumerate(targets))))
    finally:
        JOB['running'] = False
        JOB['label'] = ''
        _pending_add([])


def job_roast(topic):
    JOB['running'] = True
    JOB['label'] = '锐评进行中'
    try:
        living.append({'role': 'human', 'member': '主人',
                       'text': '【锐评】题目：' + topic, 'tokens': 0})
        for m in MEMBERS:
            config.append_memory(m['id'], '锐评题目: ' + topic)
        r1 = '【锐评 · 第一轮】题目：「%s」。请直接给结论，150 字以内。' % topic
        _pending_add([m['name'] for m in MEMBERS])
        JOB['label'] = '第一轮 · 还差 %d 位' % len(MEMBERS)
        snap1 = living.tail(16)

        def round_one(m):
            try:
                _reply(m, snap1, r1)
            except Exception as e:
                _pending_done(m['name'])
                living.append({'role': 'member', 'member': m['name'],
                               'text': '（出错：%s）' % str(e)[:120],
                               'tokens': 0, 'ok': False})

        with ThreadPoolExecutor(max_workers=len(MEMBERS)) as pool:
            list(pool.map(round_one, MEMBERS))

        r2 = ('【锐评 · 第二轮】请锐评上面其他成员的发言：'
              '谁在糊弄、谁最离谱、谁最靠谱。点名说，别客气，100 字以内。')
        _pending_add([m['name'] for m in MEMBERS])
        JOB['label'] = '第二轮 · 还差 %d 位' % len(MEMBERS)
        snap2 = living.tail(16)

        def round_two(m):
            try:
                _reply(m, snap2, r2)
            except Exception as e:
                _pending_done(m['name'])
                living.append({'role': 'member', 'member': m['name'],
                               'text': '（出错：%s）' % str(e)[:120],
                               'tokens': 0, 'ok': False})

        with ThreadPoolExecutor(max_workers=len(MEMBERS)) as pool:
            list(pool.map(round_two, MEMBERS))
    finally:
        JOB['running'] = False
        JOB['label'] = ''


def _spawn(fn, *args):
    t = threading.Thread(target=fn, args=args, daemon=True)
    t.start()


WEB = os.path.join(config.FAMILY, 'web')
AVATARS = os.path.join(config.CONFIG_DIR, 'avatars')
UPLOADS = os.path.join(config.DATA_DIR, 'uploads')
STATIC = {'/': 'index.html', '/index.html': 'index.html',
          '/app.js': 'app.js', '/style.css': 'style.css'}

AVATAR_EXTS = ('.png', '.jpg', '.jpeg', '.webp', '.gif')
AVATAR_CTYPES = {'png': 'image/png', 'jpg': 'image/jpeg', 'jpeg': 'image/jpeg',
                 'webp': 'image/webp', 'gif': 'image/gif'}


def avatar_of(member_id):
    """找该成员的头像文件，返回 URL 或 None。"""
    for ext in AVATAR_EXTS:
        if os.path.isfile(os.path.join(AVATARS, member_id + ext)):
            return '/avatars/' + member_id + ext
    return None


SKILL_UNUSED = None


def _user_public():
    user = config.load_user()
    av = avatar_of('me')
    return {'name': user['name'], 'avatar': av}


def _save_avatar(who, data_url):
    """把 data URL 写成 config/avatars/<who>.<ext>（限制 3MB、只收图片）。"""
    import base64
    if not isinstance(data_url, str) or ',' not in data_url:
        return '图片数据不合法'
    head, b64 = data_url.split(',', 1)
    if 'image/' not in head:
        return '只支持图片文件'
    try:
        raw = base64.b64decode(b64)
    except Exception:
        return '图片解码失败'
    if len(raw) > 3 * 1024 * 1024:
        return '图片太大（上限 3 MB）'
    ext = 'png'
    if 'jpeg' in head or 'jpg' in head:
        ext = 'jpg'
    elif 'webp' in head:
        ext = 'webp'
    os.makedirs(AVATARS, exist_ok=True)
    # 清掉同名的其它扩展名，避免两份并存
    for old in AVATAR_EXTS:
        p = os.path.join(AVATARS, who + old)
        if old != '.' + ext and os.path.isfile(p):
            try:
                os.remove(p)
            except OSError:
                pass
    with open(os.path.join(AVATARS, who + '.' + ext), 'wb') as f:
        f.write(raw)
    return ''


def _review_member(member):
    return {
        'id': member['id'], 'name': member['name'], 'model': member['model'],
        'avatar': avatar_of(member['id']), 'emoji': member.get('emoji', ''),
        'ready': bool(config.load_credential(member.get('key_env'))),
    }


class Handler(BaseHTTPRequestHandler):
    server_version = 'Family/0.1'

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body, ctype='application/json; charset=utf-8', cors=True):
        if isinstance(body, str):
            body = body.encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        if cors:
            self.send_header('Access-Control-Allow-Origin', '*')
        else:
            self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200, cors=True):
        self._send(code, json.dumps(obj, ensure_ascii=False), cors=cors)

    def _start_review(self):
        try:
            if self.headers.get('Origin') not in (None, 'http://' + self.headers.get('Host', '')):
                raise reviews.ReviewError('来源不匹配', 403)
            if self.headers.get_content_type() != 'application/json':
                raise reviews.ReviewError('需要 JSON 请求', 415)
            length = int(self.headers.get('Content-Length', 0))
            if not 0 < length <= reviews.MAX_REQUEST_BYTES:
                raise reviews.ReviewError('请求体太大或为空', 413)
            data = json.loads(self.rfile.read(length).decode('utf-8'))
            run = review_desk.start(data, MEMBERS, _review_member)
        except reviews.ReviewError as exc:
            self._json({'ok': False, 'error': str(exc)}, exc.status, cors=False)
        except (ValueError, UnicodeError):
            self._json({'ok': False, 'error': '请求格式无效'}, 400, cors=False)
        else:
            self._json({'ok': True, 'run': run}, 202, cors=False)

    def do_GET(self):
        from urllib.parse import urlparse, parse_qs
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        if parsed.path.startswith('/uploads/'):
            name = os.path.basename(parsed.path)
            p = os.path.join(UPLOADS, name)
            ext = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
            if os.path.isfile(p) and ext in AVATAR_CTYPES:
                with open(p, 'rb') as fh:
                    self._send(200, fh.read(), AVATAR_CTYPES[ext], cors=False)
                return
            self._json({'error': 'not found'}, 404)
            return
        if parsed.path.startswith('/avatars/'):
            name = os.path.basename(parsed.path)
            p = os.path.join(AVATARS, name)
            ext = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
            if os.path.isfile(p) and ext in AVATAR_CTYPES:
                with open(p, 'rb') as f:
                    self._send(200, f.read(), ctype=AVATAR_CTYPES[ext])
                return
            self._json({'error': 'missing'}, 404)
            return
        # 静态资源：白名单后缀，直接从 web/ 读取（图标等）
        _ext = os.path.splitext(parsed.path)[1].lower()
        if _ext in ('.png', '.ico', '.svg', '.jpg', '.jpeg', '.webp', '.js', '.css'):
            _p = os.path.join(WEB, os.path.basename(parsed.path))
            if os.path.isfile(_p):
                ctype = {'.png': 'image/png', '.ico': 'image/x-icon',
                         '.svg': 'image/svg+xml', '.jpg': 'image/jpeg',
                         '.jpeg': 'image/jpeg', '.webp': 'image/webp',
                         '.js': 'application/javascript; charset=utf-8',
                         '.css': 'text/css; charset=utf-8'}[_ext]
                with open(_p, 'rb') as fh:
                    self._send(200, fh.read(), ctype)
                return
        if parsed.path in STATIC:
            p = os.path.join(WEB, STATIC[parsed.path])
            if os.path.exists(p):
                with open(p, 'rb') as f:
                    self._send(200, f.read(),
                               ctype='text/html' if p.endswith('.html') else
                                     'application/javascript' if p.endswith('.js') else
                                     'text/css')
                return
            self._json({'error': 'missing'}, 404)
            return
        if self.path.startswith('/api/memory') or parsed.path == '/api/memory':
            member_id = (query.get('member') or [''])[0]
            hit = next((m for m in MEMBERS if m['id'] == member_id), None)
            if not hit:
                self._json({'error': 'no member'}, 404)
                return
            self._json({'member': hit['name'],
                        'text': config.load_memory(member_id, max_chars=4000)})
            return
        if self.path == '/api/state' or parsed.path == '/api/state':
            room_name = (query.get('room') or ['living'])[0]
            self._json(self._state(room_name), cors=not room_name.startswith('dm-'))
            return
        if parsed.path == '/api/review':
            self._json({'ok': True, 'run': review_desk.state()}, cors=False)
            return
        if parsed.path == '/api/review/options':
            self._json({'ok': True, 'models': [_review_member(m) for m in MEMBERS],
                        'min': reviews.MIN_REVIEWERS, 'max': reviews.MAX_REVIEWERS,
                        'max_brief': reviews.MAX_BRIEF, 'max_output': reviews.MAX_OUTPUT}, cors=False)
            return
        if parsed.path == '/api/config':
            self._json(self._config())
            return
        if parsed.path == '/api/stats':
            self._json(self._stats())
            return
        if parsed.path == '/api/audit':
            self._json(self._audit())
            return
        if parsed.path == '/api/backup':
            self._json(self._backup())
            return
        if parsed.path == '/api/backups':
            self._json(self._backups())
            return
        if parsed.path == '/api/requests':
            self._json({'pending': config.list_requests('pending', 40),
                        'recent': config.list_requests('all', 12)})
            return
        if parsed.path == '/api/tasks':
            self._json({'tasks': board.all(), 'open': board.open_count()})
            return
        if parsed.path == '/api/models':
            mid = (query.get('member') or [''])[0]
            refresh = (query.get('refresh') or ['0'])[0] in ('1', 'true')
            self._json(self._models(mid, refresh))
            return
        self._json({'error': 'not found'}, 404)

    def _summarize_round(self, room_name):
        """让一个便宜成员把最近一轮多个回答提炼成共识/分歧/建议。"""
        if JOB.get('running'):
            return {'ok': False, 'error': '还有人在说话，等这一轮结束再提炼'}
        room = get_room(room_name)
        msgs = [m for m in room.all()[-14:]
                if m.get('role') in ('member', 'human', 'link')]
        answers = [m for m in msgs if m.get('role') == 'member' and m.get('ok')]
        if len(answers) < 2:
            return {'ok': False, 'error': '这一轮有效回答不足 2 条，没法比较'}
        # 挑最便宜的成员当裁判（优先最小的模型）
        cheap_order = ('deepseek', 'qwen', 'gpt', 'gemini', 'claude', 'grok')
        pick = MEMBERS[0]
        for want in cheap_order:
            found = next((m for m in MEMBERS if m['id'] == want), None)
            if found:
                pick = found
                break
        lines = []
        for m in msgs:
            who = '主人' if m.get('role') == 'human' else m.get('member', '?')
            text = (m.get('text') or '').replace('\n', ' ')
            if len(text) > 400:
                text = text[:400] + '…'
            lines.append('[%s] %s' % (who, text))
        prompt = (
            '下面是同一轮提问里，几个不同的 AI 分别给出的回答。\n'
            '请提炼成三行，每行不超过 60 字，不要客套：\n'
            '共识：<大家都同意的>\n'
            '分歧：<互相矛盾的地方，点出是谁和谁不一致>\n'
            '建议：<你倾向采信哪一条，为什么>\n\n'
            + '\n'.join(lines)
        )
        t0 = time.time()
        res = adapters.chat(pick, prompt, 500, 0.4, memory='')
        if not res.get('ok'):
            return {'ok': False, 'error': _friendly_error(res.get('error'))}
        room.append({'role': 'summary', 'member': '本轮结论',
                     'model': pick['model'],
                     'text': res['text'], 'tokens': res.get('tokens', 0),
                     'cache': res.get('cache_hit', 0),
                     'ms': round(time.time() - t0, 1), 'ok': True})
        # 结论进记忆：下次它们还记得这一轮吵出了什么
        one_line = ' '.join(res['text'].split())[:160]
        for m in MEMBERS:
            config.append_memory(m['id'], '本轮结论·' + one_line)
        return {'ok': True, 'text': res['text'],
                'tokens': res.get('tokens', 0), 'by': pick['name']}

    def _save_settings(self, data):
        """改全局参数与主人昵称（只收白名单字段）。"""
        global SETTINGS
        allowed = ('max_tokens', 'roast_rounds', 'temperature',
                   'timeout_seconds', 'ctx_budget', 'ctx_entry_max',
                   'max_tool_rounds', 'shell_enabled', 'shell_timeout', 'acl_read_roots', 'acl_write_roots',
                   'acl_deny', 'net_enabled')
        settings = dict(SETTINGS)
        for k in allowed:
            if k not in data:
                continue
            v = data[k]
            if k == 'net_enabled':
                settings[k] = bool(v)
                continue
            if k in ('temperature',):
                try:
                    settings[k] = max(0.0, min(2.0, float(v)))
                except (TypeError, ValueError):
                    pass
                continue
            if k.startswith('acl_'):
                settings[k] = str(v or '').strip()
                continue
            try:
                settings[k] = max(1, int(v))
            except (TypeError, ValueError):
                pass
        config.save_members(MEMBERS, settings)
        reload_members()
        if data.get('user_name'):
            config.save_user(name=str(data['user_name']))
        return {'ok': True, 'settings': {
            k: SETTINGS[k] for k in allowed if k in SETTINGS}}

    def _import_roster(self):
        """导入 config\roster.sample.json 里的示例阵容（不含任何密钥）。"""
        path = os.path.join(config.CONFIG_DIR, 'roster.sample.json')
        if not os.path.isfile(path):
            return {'ok': False, 'error': '找不到样本文件 config\\roster.sample.json'}
        try:
            with open(path, encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            return {'ok': False, 'error': '读取样例失败：%s' % e}
        existing = {m.get('id') for m in MEMBERS}
        added = 0
        for m in data.get('members') or []:
            if not m.get('id') or m.get('id') in existing:
                continue
            member = {k: v for k, v in m.items() if not k.startswith('_')}
            member.pop('image_model', None)
            config.upsert_member(member)
            added += 1
        reload_members()
        return {'ok': True, 'added': added,
                'total': len(MEMBERS),
                'hint': '记得在「🔑 密钥管理」或成员编辑里填上各自的 API Key'}

    def _summarize(self, member_id):
        """让成员把自己的流水记忆提炼成长期要点（一次模型调用）。"""
        hit = next((m for m in MEMBERS if m['id'] == member_id), None)
        if not hit:
            return {'ok': False, 'error': '没有这个成员'}
        raw = config.load_memory(member_id, max_chars=4000, scope='public')
        dm = config.load_memory(member_id, max_chars=2000, scope='dm')
        if not raw and not dm:
            return {'ok': False, 'error': '这个成员还没有记忆可整理'}
        prompt = (
            '下面是你自己最近的对话记录（可能很碎）。请提炼出最多 6 条'
            '值得长期记住的要点：主人的偏好、约定、结论、重要事实。\n'
            '只输出要点，每条以「- 」开头，一行一条，不要解释、不要客套。\n\n'
            + (('【公共】\n' + raw) if raw else '')
            + (('\n【私聊】\n' + dm) if dm else '')
        )
        res = adapters.chat(hit, prompt, 500, 0.5, memory='')
        if not res.get('ok'):
            return {'ok': False, 'error': _friendly_error(res.get('error'))}
        text = (res.get('text') or '').strip()
        lines = [x.strip() for x in text.splitlines() if x.strip()]
        added = 0
        for line in lines:
            if not line.startswith('-'):
                line = '- ' + line.lstrip('·•*0123456789.、 ')
            line = line[2:].strip()
            if line:
                config.append_point(member_id, line)
                added += 1
        return {'ok': True, 'added': added,
                'points': config.load_points(member_id, 2000),
                'tokens': res.get('tokens', 0)}

    def _backups(self):
        root = os.path.join(config.FAMILY, 'backups')
        rows = []
        if os.path.isdir(root):
            for name in sorted(os.listdir(root), reverse=True):
                if not name.lower().endswith('.zip'):
                    continue
                full = os.path.join(root, name)
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                rows.append({'name': name,
                             'size_kb': round(st.st_size / 1024),
                             'time': time.strftime(
                                 '%Y-%m-%d %H:%M', time.localtime(st.st_mtime))})
        return {'backups': rows[:30]}

    def _restore(self, name):
        """把 backups 里的某个 zip 恢复到 config/ 与 data/（先自动备份当前状态）。"""
        import shutil
        import zipfile
        if not name or os.sep in name or '/' in name or not name.endswith('.zip'):
            return {'ok': False, 'error': '备份文件名不合法'}
        root = config.FAMILY
        src = os.path.join(root, 'backups', name)
        if not os.path.isfile(src):
            return {'ok': False, 'error': '备份不存在：' + name}
        if JOB.get('running'):
            return {'ok': False, 'error': '还有任务在跑，稍后再恢复'}

        # 先给当前状态留一手
        self._backup()

        tmp = os.path.join(config.DATA_DIR, '_restore_tmp')
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp, exist_ok=True)
        try:
            with zipfile.ZipFile(src) as z:
                for info in z.infolist():
                    rel = info.filename.replace('\\', '/')
                    if rel.startswith('/') or '..' in rel.split('/'):
                        continue
                    if not (rel.startswith('config/') or rel.startswith('data/')):
                        continue
                    z.extract(info, tmp)
        except Exception as e:
            shutil.rmtree(tmp, ignore_errors=True)
            return {'ok': False, 'error': '解压失败：%s' % str(e)[:160]}

        if not os.path.exists(os.path.join(tmp, 'config', 'members.json')):
            shutil.rmtree(tmp, ignore_errors=True)
            return {'ok': False, 'error': '这个备份里没有 config\\members.json，不像是有效的家庭备份'}

        restored = 0
        for sub in ('config', 'data'):
            src_dir = os.path.join(tmp, sub)
            if not os.path.isdir(src_dir):
                continue
            for dirpath, _, names in os.walk(src_dir):
                rel_dir = os.path.relpath(dirpath, tmp)
                if '_restore_tmp' in rel_dir or 'webview2' in rel_dir:
                    continue
                dst_dir = os.path.join(root, rel_dir)
                os.makedirs(dst_dir, exist_ok=True)
                for n in names:
                    try:
                        shutil.copy2(os.path.join(dirpath, n),
                                     os.path.join(dst_dir, n))
                        restored += 1
                    except OSError:
                        pass
        shutil.rmtree(tmp, ignore_errors=True)
        reload_members()
        return {'ok': True, 'files': restored, 'from': name}

    def _stats(self):
        """按成员/按天统计 token 用量（扫房间记录，不额外调用模型）。"""
        rooms_dir = os.path.join(config.DATA_DIR, 'rooms')
        by_member, by_day, total = {}, {}, 0
        files = []
        if os.path.isdir(rooms_dir):
            files = [os.path.join(rooms_dir, f) for f in os.listdir(rooms_dir)
                     if f.endswith('.jsonl')]
        for path in files:
            try:
                with open(path, encoding='utf-8') as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            e = json.loads(line)
                        except ValueError:
                            continue
                        if e.get('role') != 'member':
                            continue
                        tok = e.get('tokens') or 0
                        name = e.get('member') or '?'
                        day = (e.get('ts') or '')[:10] or '?'
                        by_member[name] = by_member.get(name, 0) + tok
                        by_day[day] = by_day.get(day, 0) + tok
                        total += tok
            except OSError:
                continue
        top = sorted(by_member.items(), key=lambda kv: -kv[1])
        days = sorted(by_day.items())[-14:]
        return {'total_tokens': total, 'by_member': top, 'by_day': days,
                'rooms': len(files)}

    def _audit(self):
        path = os.path.join(config.DATA_DIR, 'audit', 'gateway.log')
        rows = []
        if os.path.exists(path):
            try:
                with open(path, encoding='utf-8') as f:
                    lines = f.readlines()[-300:]
                for line in reversed(lines):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        pass
                    if len(rows) >= 120:
                        break
            except OSError:
                pass
        return {'rows': rows}

    def _backup(self):
        import zipfile
        root = config.FAMILY
        out_dir = os.path.join(root, 'backups')
        os.makedirs(out_dir, exist_ok=True)
        stamp = time.strftime('%Y%m%d_%H%M%S')
        target = os.path.join(out_dir, 'family_%s.zip' % stamp)
        skip_dirs = ('webview2', 'backups', '.venv', '__pycache__')
        skipped = 0
        try:
            with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as z:
                for sub in ('config', 'data'):
                    base = os.path.join(root, sub)
                    for dirpath, dirs, names in os.walk(base):
                        dirs[:] = [d for d in dirs if d not in skip_dirs]
                        for n in names:
                            full = os.path.join(dirpath, n)
                            rel = os.path.relpath(full, root)
                            try:
                                z.write(full, rel)
                            except (PermissionError, OSError):
                                skipped += 1
        except Exception as e:
            return {'ok': False, 'error': str(e)[:200]}
        return {'ok': True, 'file': target, 'skipped': skipped,
                'size_kb': round(os.path.getsize(target) / 1024)}

    def _images_to_dataurls(self, urls):
        """把 /uploads/xxx.png 这类地址读成 data URL；只认本地上传目录里的文件。"""
        import base64
        out = []
        for u in (urls or [])[:4]:
            name = os.path.basename(str(u))
            p = os.path.join(UPLOADS, name)
            if not os.path.isfile(p):
                continue
            ext = name.rsplit('.', 1)[-1].lower()
            ctype = AVATAR_CTYPES.get(ext)
            if not ctype:
                continue
            try:
                with open(p, 'rb') as fh:
                    raw = fh.read()
            except OSError:
                continue
            if len(raw) > 8 * 1024 * 1024:
                continue
            out.append('data:%s;base64,%s' % (
                ctype, base64.b64encode(raw).decode()))
        return out

    def _upload_image(self, data):
        """收一张图（data URL），存到 data/uploads/，返回可引用的 URL。"""
        import base64
        url = (data.get('data') or '')
        if not isinstance(url, str) or ',' not in url or 'image/' not in url:
            return {'ok': False, 'error': '只支持图片（data URL）'}
        try:
            raw = base64.b64decode(url.split(',', 1)[1])
        except Exception:
            return {'ok': False, 'error': '图片解码失败'}
        if len(raw) > 8 * 1024 * 1024:
            return {'ok': False, 'error': '图片太大（上限 8 MB）'}
        ext = 'png'
        head = url.split(',', 1)[0].lower()
        if 'jpeg' in head or 'jpg' in head:
            ext = 'jpg'
        elif 'webp' in head:
            ext = 'webp'
        elif 'gif' in head:
            ext = 'gif'
        os.makedirs(UPLOADS, exist_ok=True)
        name = time.strftime('%Y%m%d_%H%M%S') + '_' + str(int(time.time() * 1000) % 1000) + '.' + ext
        with open(os.path.join(UPLOADS, name), 'wb') as f:
            f.write(raw)
        return {'ok': True, 'url': '/uploads/' + name, 'kb': round(len(raw) / 1024)}

    def _config(self):
        keys = config.load_keys()
        members = []
        for m in MEMBERS:
            m2 = {k: v for k, v in m.items()}
            m2['key_set'] = bool(config.load_credential(m.get('key_env')))
            m2['image_choices'] = image_mod.image_choices(m)
            m2['avatar'] = avatar_of(m['id'])
            members.append(m2)
        return {
            'members': members,
            'presets': config.PROVIDER_PRESETS,
            'keys': sorted(keys.keys()),
            'settings': {k: v for k, v in SETTINGS.items()
                         if not str(k).startswith('acl_')},
        }

    def _configure_image(self, data):
        if not isinstance(data, dict) or set(data) != {'id', 'image_model'}:
            raise image_mod.ImageError('绘图配置字段无效')
        member = next((m for m in MEMBERS if m['id'] == data['id']), None)
        if not member:
            raise image_mod.ImageError('没有这个成员', 404)
        updated = dict(member)
        choice = data['image_model']
        if choice is None:
            updated.pop('image_model', None)
        else:
            if choice not in image_mod.image_choices(member):
                raise image_mod.ImageError('该成员不支持这个绘图模型或密钥', 403)
            if not image_mod.drawing_key(choice['key_env']):
                raise image_mod.ImageError('请在「密钥」中保存有效的 ' + choice['key_env'])
            updated['image_model'] = choice
        config.upsert_member(updated)
        reload_members()

    def _start_image(self):
        # Match the desktop listener, including port, to reject DNS rebinding.
        port = self.server.server_port
        hosts = {'127.0.0.1:%d' % port, 'localhost:%d' % port}
        host = self.headers.get('Host', '')
        try:
            if host not in hosts or self.headers.get('Origin') != 'http://' + host:
                raise image_mod.ImageError('仅允许本应用发起绘图', 403)
            if self.headers.get_content_type() != 'application/json':
                raise image_mod.ImageError('需要 JSON 请求', 415)
            length = int(self.headers.get('Content-Length', 0))
            configuring = self.path == '/api/config/image'
            if not 0 < length <= (4096 if configuring else image_mod.MAX_REQUEST):
                raise image_mod.ImageError('绘图请求太大或为空', 413)
            data = json.loads(self.rfile.read(length).decode('utf-8'))
            with image_jobs.lock:
                if configuring:
                    self._configure_image(data)
                else:
                    image_jobs.start(data, MEMBERS, get_room, UPLOADS, _spawn)
        except image_mod.ImageError as exc:
            self._json({'ok': False, 'error': str(exc)}, exc.status, cors=False)
        except (ValueError, RecursionError):
            self._json({'ok': False, 'error': '请求格式无效'}, 400, cors=False)
        else:
            self._json({'ok': True}, 200 if configuring else 202, cors=False)

    def do_POST(self):
        if self.path in ('/api/image', '/api/config/image'):
            self._start_image()
            return
        if self.path == '/api/review':
            self._start_review()
            return
        try:
            n = int(self.headers.get('Content-Length', 0))
            raw = self.rfile.read(n) if n else b'{}'
            data = json.loads(raw.decode('utf-8'))
        except Exception:
            data = {}
        if self.path == '/api/upload':
            self._json(self._upload_image(data))
            return
        if self.path == '/api/say':
            text = (data.get('text') or '').strip()
            room_name = (data.get('room') or 'living').strip() or 'living'
            images = self._images_to_dataurls(data.get('images'))
            if room_name.startswith('dm-'):
                # 私聊：房间名就决定了对象
                target = room_name[3:]
                hit = next((m for m in MEMBERS if m['id'] == target), None)
                if not hit:
                    self._json({'ok': False, 'error': '没有这个成员'}, 404)
                    return
                member_id = hit['id']
                if not text and not images:
                    self._json({'ok': False, 'error': '空消息'}, 400)
                    return
                if not text:
                    text = '（发了一张图）'
                body = (text, member_id, room_name, images)
            else:
                member_id = None
                if text.startswith('@'):
                    parts = text[1:].split(None, 1)
                    name, rest = parts[0], (parts[1] if len(parts) > 1 else '')
                    hit = next((m for m in MEMBERS
                                if m['name'] == name or m.get('alias') == name), None)
                    if hit:
                        member_id = hit['id']
                        text = rest
                if not text and not member_id and not images:
                    self._json({'ok': False, 'error': '空消息'}, 400)
                    return
                body = (text, member_id, room_name, images)
            if JOB['running']:
                self._json({'ok': False, 'error': '上一场还在进行中，稍等'}, 409)
                return
            _spawn(job_say, *body)
            self._json({'ok': True})
            return
        if self.path == '/api/roast':
            topic = (data.get('topic') or '').strip()
            if not topic:
                self._json({'ok': False, 'error': '题目不能为空'}, 400)
                return
            if JOB['running']:
                self._json({'ok': False, 'error': '上一场还在进行中，稍等'}, 409)
                return
            _spawn(job_roast, topic)
            self._json({'ok': True})
            return
        if self.path == '/api/clear':
            room_name = (data.get('room') or 'living').strip() or 'living'
            with image_jobs.lock:
                if JOB['running'] or image_jobs.running(room_name):
                    self._json({'ok': False, 'error': '还在进行中，稍等'}, 409)
                    return
                arc = get_room(room_name).clear()
            self._json({'ok': True, 'archived': arc})
            return
        if self.path == '/api/backup':
            self._json(self._backup())
            return
        if self.path == '/api/summarize':
            self._json(self._summarize_round(
                (data.get('room') or 'living').strip() or 'living'))
            return
        if self.path == '/api/settings':
            self._json(self._save_settings(data))
            return
        if self.path == '/api/avatar':
            who = (data.get('id') or '').strip()
            if not who:
                return self._json({'ok': False, 'error': '缺 id'}, 400)
            err = _save_avatar(who, data.get('data'))
            if err:
                return self._json({'ok': False, 'error': err}, 400)
            if who == 'me':
                config.save_user(avatar=who + '.' + 'png')
            self._json({'ok': True, 'url': avatar_of(who)})
            return
        if self.path == '/api/avatar/remove':
            who = (data.get('id') or '').strip()
            for ext in AVATAR_EXTS:
                p = os.path.join(AVATARS, who + ext)
                if os.path.isfile(p):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
            if who == 'me':
                config.save_user(clear_avatar=True)
            self._json({'ok': True})
            return
        if self.path == '/api/config/roster':
            self._json(self._import_roster())
            return
        if self.path == '/api/requests/decide':
            rid = data.get('id')
            action = (data.get('action') or '').strip()
            item = config.decide_request(rid, action)
            if not item:
                self._json({'ok': False, 'error': '没有这条申请'}, 404)
                return
            # 永久允许 → 直接写进可写目录
            if action == 'allow_always':
                roots = [x for x in _split_csv(SETTINGS.get('acl_write_roots'))]
                p = item['path']
                if p and p not in roots:
                    roots.append(p)
                    new_settings = dict(SETTINGS)
                    new_settings['acl_write_roots'] = ','.join(roots)
                    config.save_members(MEMBERS, new_settings)
                    reload_members()
            room = get_room('living')
            if item['status'] == 'allowed':
                txt = '【权限】主人批准了 %s 的写入申请（%s）：%s' % (
                    item['member'],
                    '仅一次' if item['grant'] == 'once' else '长期', item['path'])
            else:
                txt = '【权限】主人拒绝了 %s 的写入申请：%s' % (
                    item['member'], item['path'])
            room.append({'role': 'summary', 'member': '权限',
                         'model': '', 'text': txt, 'tokens': 0, 'ok': True})
            self._json({'ok': True, 'item': item})
            return
        if self.path == '/api/restore':
            self._json(self._restore((data.get('name') or '').strip()))
            return
        if self.path == '/api/memory/summarize':
            self._json(self._summarize(data.get('id') or ''))
            return
        if self.path == '/api/tasks/add':
            title = (data.get('title') or '').strip()
            if not title:
                self._json({'ok': False, 'error': '标题不能为空'}, 400)
                return
            files = data.get('files') or ''
            if isinstance(files, str):
                files = [x.strip() for x in files.replace(';', ',').split(',')]
            tid = board.add(title, data.get('detail') or '', files, owner='')
            self._json({'ok': True, 'id': tid})
            return
        if self.path == '/api/tasks/complete':
            self._json({'ok': True,
                        'msg': board.complete(data.get('id'), '主人',
                                              force=True)})
            return
        if self.path == '/api/tasks/delete':
            n = board.remove(data.get('id'))
            self._json({'ok': bool(n), 'msg': '已删除' if n else '没找到'})
            return
        if self.path == '/api/config/member':
            self._json(self._save_member(data))
            return
        if self.path == '/api/config/member/delete':
            mid = (data.get('id') or '').strip()
            if not mid:
                self._json({'ok': False, 'error': '缺 id'}, 400)
                return
            left = config.delete_member(mid)
            reload_members()
            self._json({'ok': True, 'left': left})
            return
        if self.path == '/api/config/key':
            try:
                env = config.save_key(data.get('env'), data.get('value') or '')
            except Exception as e:
                self._json({'ok': False, 'error': str(e)}, 400)
                return
            self._json({'ok': True, 'env': env})
            return
        if self.path == '/api/member/switch':
            self._json(self._switch_member(data))
            return
        self._json({'error': 'not found'}, 404)

    def _models(self, mid, refresh=False):
        """列出某成员可用的模型：直接问它的 base_url，缓存 10 分钟。"""
        hit = next((m for m in MEMBERS if m['id'] == mid), None)
        if not hit:
            return {'ok': False, 'error': '没有这个成员：%s' % mid}
        global _MODELS_CACHE
        now = time.time()
        cache = _MODELS_CACHE.get(mid)
        if cache and not refresh and now - cache['ts'] < 600:
            return {'ok': True, 'models': cache['models'],
                    'current': hit['model'], 'cached': True,
                    'ts': int(cache['ts'])}
        base = (hit.get('base_url') or '').rstrip('/')
        key = config.load_credential(hit.get('key_env') or '')
        if not key:
            return {'ok': False,
                    'error': '没有 %s 的 key' % (hit.get('key_env') or '?')}
        ids = []
        err = ''
        for url in (base + '/models', base + '/v1/models'):
            try:
                resp = adapters._get_json(url, key, 20)
                for item in (resp.get('data') or []):
                    mid2 = item.get('id')
                    if mid2 and mid2 not in ids:
                        ids.append(mid2)
                if ids:
                    break
            except Exception as e:  # noqa: BLE001
                err = str(e)[:120]
        if not ids:
            return {'ok': False, 'error': '取不到模型列表：%s' % (err or '空响应'),
                    'current': hit['model']}
        ids.sort()
        _MODELS_CACHE[mid] = {'ts': now, 'models': ids}
        return {'ok': True, 'models': ids, 'current': hit['model'],
                'cached': False, 'ts': int(now)}

    def _switch_member(self, data):
        """运行时切换模型 / 推理等级，立即生效并落盘。"""
        mid = (data.get('id') or '').strip()
        if not mid:
            return {'ok': False, 'error': '缺 id'}
        fields = {}
        for key in ('model', 'effort', 'fallback'):
            if key in data:
                fields[key] = data.get(key) or ''
        if not fields:
            return {'ok': False, 'error': '没有要改的字段'}
        member, err = config.update_member_fields(mid, **fields)
        if err:
            return {'ok': False, 'error': err}
        reload_members()
        return {'ok': True,
                'member': {'id': member['id'], 'name': member['name'],
                           'model': member['model'],
                           'effort': config.member_effort(member),
                           'fallback': member.get('fallback', '')},
                'effort_levels': list(config.EFFORT_LEVELS),
                'effort_labels': config.EFFORT_LABELS}

    def _save_member(self, data):
        mid = (data.get('id') or '').strip().lower()
        name = (data.get('name') or '').strip()
        model = (data.get('model') or '').strip()
        base_url = (data.get('base_url') or '').strip()
        if not mid or not name or not model or not base_url:
            return {'ok': False,
                    'error': 'id / 显示名 / 模型 / base_url 都必须填'}
        if not mid.replace('-', '').replace('_', '').isalnum():
            return {'ok': False, 'error': 'id 只能用字母数字和 - _'}
        if not base_url.startswith(('http://', 'https://')):
            return {'ok': False, 'error': 'base_url 必须以 http(s):// 开头'}
        member = {
            'id': mid,
            'name': name,
            'provider': (data.get('provider') or mid).strip(),
            'base_url': base_url,
            'key_env': (data.get('key_env') or mid.upper() + '_API_KEY').strip(),
            'model': model,
            'fallback': (data.get('fallback') or '').strip(),
            'style': (data.get('style') or '简洁直接').strip(),
            'color': (data.get('color') or '#5b7cfa').strip(),
            'emoji': (data.get('emoji') or '🤖').strip(),
            'org': (data.get('org') or '').strip(),
            'founder': (data.get('founder') or '').strip(),
        }
        if data.get('vision'):
            member['vision'] = True
        if data.get('api_key'):
            config.save_key(member['key_env'], data['api_key'].strip())
        previous = next((m for m in MEMBERS if m['id'] == mid), {})
        if previous.get('image_model') in image_mod.image_choices(member):
            member['image_model'] = previous['image_model']
        created = config.upsert_member(member)
        reload_members()
        return {'ok': True, 'created': created, 'member': member}

    def _state(self, room_name='living'):
        room = get_room(room_name)
        member = next((m for m in MEMBERS if 'dm-' + m['id'] == room_name), {})
        route = image_mod.selected_route(member)
        image_model = None
        if route and image_mod.drawing_key(image_mod.ROUTES[route][1]):
            image_model = member['image_model']
        with image_jobs.lock:
            image_running = image_jobs.running(room_name)
            msgs = room.all()[-200:]
        return {
            'room': room_name,
            'members': [
                {'id': m['id'], 'name': m['name'], 'model': m['model'],
                 'effort': config.member_effort(m),
                 'color': m.get('color', '#888'), 'emoji': m.get('emoji', ''),
                 'alias': m.get('alias'), 'avatar': avatar_of(m['id'])}
                for m in MEMBERS
            ],
            'messages': msgs,
            'job': JOB.copy(),
            'image_running': image_running,
            'image_model': image_model,
            'user': _user_public(),
            'total_tokens': sum(x.get('tokens', 0) for x in msgs),
        }


def serve(port=8760):
    config.ensure_dirs()
    httpd = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    print('家庭已启动: http://127.0.0.1:%d/' % port, flush=True)
    httpd.serve_forever()


if __name__ == '__main__':
    serve(8760)
