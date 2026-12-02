# -*- coding: utf-8 -*-
"""acl：权限网关。所有文件操作必须走这里。

Phase 3 规则：
  · 只读，不提供写/删
  · 路径必须落在 read_roots 之内
  · 命中 deny 前缀一律拒绝（密钥目录、配置、venv 等）
  · 每次调用都写审计日志
"""
import fnmatch
import json
import os
import shutil
import subprocess
import threading
import time

import config

MAX_FILE_BYTES = 200 * 1024      # 单文件读取上限
MAX_LIST = 200                   # 列目录条数上限
MAX_SEARCH_FILES = 400           # 搜索扫描文件数上限
TEXT_EXT = {
    '.cs', '.py', '.js', '.ts', '.json', '.md', '.txt', '.yml', '.yaml',
    '.xml', '.cfg', '.ini', '.log', '.csv', '.html', '.css', '.sh', '.bat',
    '.ps1', '.c', '.cpp', '.h', '.java', '.lua',
}


def _norm(p):
    return os.path.normcase(os.path.normpath(os.path.abspath(p)))


class Gateway:
    def __init__(self):
        settings = config.load_settings()
        self.read_roots_raw = [_expand(p) for p in
                               _split(settings.get('acl_read_roots'))]
        self.write_roots_raw = [_expand(p) for p in
                                _split(settings.get('acl_write_roots'))]
        self.deny_raw = [_expand(p) for p in _split(settings.get('acl_deny'))]
        self.read_roots = [_norm(p) for p in self.read_roots_raw]
        self.write_roots = [_norm(p) for p in self.write_roots_raw]
        self.deny = [_norm(p) for p in self.deny_raw]
        # 命令执行的开关与限制（默认关闭）
        self.shell_enabled = bool(settings.get('shell_enabled'))
        self.shell_timeout = min(60, max(5, int(
            settings.get('shell_timeout') or 20)))
        self.net_enabled = str(settings.get('net_enabled', 'true')).lower() in (
            'true', '1', 'yes')
        self.audit_path = os.path.join(config.DATA_DIR, 'audit', 'gateway.log')
        config.ensure_dirs()
        # 版本追踪（防止互相覆盖）+ 工具结果缓存（防重复读同一文件）
        self._lock = threading.RLock()
        self._versions = {}      # 归一化路径 -> (mtime_ns, size)
        self._cache = {}         # (member, tool, args) -> (时间戳, 结果)
        self._cache_ttl = 30
        self._cache_hits = 0

    # ---------- 版本与缓存 ----------
    def _sig(self, p):
        try:
            st = os.stat(p)
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _remember(self, p):
        with self._lock:
            self._versions[p] = self._sig(p)

    def _conflict(self, p, path_display):
        """读取之后文件被别人改过 → 拒绝写入。"""
        with self._lock:
            seen = self._versions.get(p)
        cur = self._sig(p)
        if seen is not None and cur is not None and seen != cur:
            return ('拒绝写入：%s 在你读取之后被改过（版本冲突），'
                    '请重新读一次再改，不要覆盖别人的改动' % path_display)
        return ''

    def _cache_key(self, member, name, args):
        return (member, name, json.dumps(args, ensure_ascii=False, sort_keys=True))

    def _cache_get(self, key):
        with self._lock:
            hit = self._cache.get(key)
            if hit and time.time() - hit[0] <= self._cache_ttl:
                self._cache_hits += 1
                return hit[1]
            if hit:
                self._cache.pop(key, None)
        return None

    def _cache_put(self, key, value):
        with self._lock:
            self._cache[key] = (time.time(), value)

    def _cache_clear(self):
        with self._lock:
            self._cache.clear()

    # ---------- 审计 ----------
    def audit(self, member, action, path, result, detail=''):
        try:
            with open(self.audit_path, 'a', encoding='utf-8') as f:
                f.write(json.dumps({
                    'ts': time.strftime('%Y-%m-%d %H:%M:%S'),
                    'member': member,
                    'action': action,
                    'path': path,
                    'result': result,
                    'detail': detail[:200],
                }, ensure_ascii=False) + '\n')
        except OSError:
            pass

    # ---------- 判定 ----------
    def check(self, member, action, path):
        """返回 (允许?, 归一化路径, 拒绝原因)"""
        if not path or not str(path).strip():
            return False, '', '空路径'
        p = _norm(path)
        for d in self.deny:
            if p == d or p.startswith(d + os.sep):
                return False, p, '命中禁地'
        for r in self.read_roots:
            if p == r or p.startswith(r + os.sep):
                return True, p, ''
        return False, p, '不在授权目录内'

    # ---------- 工具实现 ----------
    def read_file(self, member, path):
        ok, p, why = self.check(member, 'read_file', path)
        if not ok:
            self.audit(member, 'read_file', path, 'denied', why)
            return '拒绝：%s（%s）' % (path, why)
        if not os.path.isfile(p):
            self.audit(member, 'read_file', p, 'missing')
            return '文件不存在：%s' % path
        ext = os.path.splitext(p)[1].lower()
        if ext and ext not in TEXT_EXT:
            self.audit(member, 'read_file', p, 'denied', '非文本扩展名 ' + ext)
            return '拒绝：%s 不是文本文件（%s）' % (path, ext)
        size = os.path.getsize(p)
        with open(p, 'rb') as f:
            raw = f.read(MAX_FILE_BYTES)
        if b'\x00' in raw[:2048]:
            self.audit(member, 'read_file', p, 'denied', 'binary')
            return '拒绝：%s 看起来是二进制文件' % path
        text = raw.decode('utf-8', errors='replace')
        trunc = '（内容过大，只读到前 %d KB）\n' % (MAX_FILE_BYTES // 1024) \
            if size > MAX_FILE_BYTES else ''
        self.audit(member, 'read_file', p, 'ok', '%d bytes' % size)
        self._remember(p)
        return trunc + text

    def list_dir(self, member, path):
        ok, p, why = self.check(member, 'list_dir', path)
        if not ok:
            self.audit(member, 'list_dir', path, 'denied', why)
            return '拒绝：%s（%s）' % (path, why)
        if not os.path.isdir(p):
            self.audit(member, 'list_dir', p, 'missing')
            return '目录不存在：%s' % path
        items = []
        try:
            for name in sorted(os.listdir(p)):
                full = os.path.join(p, name)
                if os.path.isdir(full):
                    items.append(name + '/')
                else:
                    try:
                        items.append('%s  (%d B)' % (name, os.path.getsize(full)))
                    except OSError:
                        items.append(name)
                if len(items) >= MAX_LIST:
                    items.append('...（还有更多，已截断）')
                    break
        except OSError as e:
            self.audit(member, 'list_dir', p, 'error', str(e))
            return '读取目录失败：%s' % e
        self.audit(member, 'list_dir', p, 'ok', '%d 项' % len(items))
        return '目录 %s：\n%s' % (path, '\n'.join(items))

    def search_code(self, member, path, pattern):
        ok, p, why = self.check(member, 'search_code', path)
        if not ok:
            self.audit(member, 'search_code', path, 'denied', why)
            return '拒绝：%s（%s）' % (path, why)
        if not pattern or len(pattern) > 200:
            return '拒绝：搜索词为空或过长'
        hits, scanned = [], 0
        for root, dirs, files in os.walk(p):
            if _norm(root) in [d for d in self.deny]:
                dirs[:] = []
                continue
            dirs[:] = [d for d in dirs
                       if _norm(os.path.join(root, d)) not in self.deny]
            for fn in files:
                if os.path.splitext(fn)[1].lower() not in TEXT_EXT:
                    continue
                full = os.path.join(root, fn)
                scanned += 1
                if scanned > MAX_SEARCH_FILES:
                    hits.append('...（扫描文件数达上限 %d，已截断）' % MAX_SEARCH_FILES)
                    break
                try:
                    with open(full, encoding='utf-8', errors='replace') as f:
                        for i, line in enumerate(f, 1):
                            if pattern in line:
                                rel = os.path.relpath(full, p)
                                hits.append('%s:%d: %s' % (rel, i, line.strip()[:160]))
                                if len(hits) >= 40:
                                    break
                except OSError:
                    continue
                if len(hits) >= 40:
                    break
            if len(hits) >= 40 or scanned > MAX_SEARCH_FILES:
                break
        self.audit(member, 'search_code', p, 'ok',
                   'pattern=%s hits=%d scanned=%d' % (pattern, len(hits), scanned))
        if not hits:
            return '没有命中（扫描了 %d 个文件）' % scanned
        return '命中 %d 条：\n%s' % (len(hits), '\n'.join(hits))

    # 明显危险或与"验证代码"无关的命令
    SHELL_DENY = (
        'format ', 'diskpart', 'bcdedit', 'shutdown', 'restart-computer',
        'reg delete', 'reg add', 'regedit', 'net user', 'net localgroup',
        'takeown', 'icacls', 'cacls', 'runas', 'sc create', 'sc delete',
        'del /s', 'del /f', 'rd /s', 'rmdir /s', 'rm -rf', 'rm -r',
        'powershell -enc', 'powershell -encodedcommand', 'invoke-expression',
        'iex ', 'bitsadmin', 'certutil -urlcache', 'mshta',
        'curl http', 'curl https', 'wget http', 'wget https',
        'schtasks', 'wmic', 'vssadmin', 'netsh firewall',
    )

    def run_command(self, member, command):
        """在可写目录里执行一条命令（默认关闭，带超时与输出上限）。"""
        if not self.shell_enabled:
            self.audit(member, 'run_command', command[:80], 'denied',
                       'shell disabled')
            return ('主人没有开启命令执行。你只能用读文件、写文件、搜索这些工具。'
                    '（主人可在「⚙ 设置」里打开，但请不要主动要求他开）')
        cmd = (command or '').strip()
        if not cmd:
            return '拒绝：命令为空'
        low = cmd.lower()
        for bad in self.SHELL_DENY:
            if bad in low:
                self.audit(member, 'run_command', cmd[:80], 'denied',
                           'blocked: %s' % bad.strip())
                return ('拒绝执行：命令里包含危险操作「%s」。'
                        '这个工具只用来验证代码，不是拿来改系统的。' % bad.strip())
        work = self.write_roots_raw[0] if self.write_roots_raw else None
        if not work or not os.path.isdir(work):
            return '拒绝：没有可用的工作目录'
        try:
            proc = subprocess.run(
                cmd, shell=True, cwd=work, timeout=self.shell_timeout,
                capture_output=True, text=True, errors='replace',
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except subprocess.TimeoutExpired:
            self.audit(member, 'run_command', cmd[:80], 'timeout', '')
            return '命令超时（超过 %d 秒），已终止' % self.shell_timeout
        except Exception as e:
            self.audit(member, 'run_command', cmd[:80], 'error', str(e)[:120])
            return '命令执行失败：%s' % e
        out = ((proc.stdout or '') + (proc.stderr or '')).strip()
        code = proc.returncode
        self.audit(member, 'run_command', cmd[:80],
                   'ok' if code == 0 else 'exit %s' % code, '')
        if not out:
            out = '（没有输出）'
        if len(out) > 4000:
            out = out[:4000] + '\n…（输出过长已截断）'
        return '退出码 %s\n%s' % (code, out)

    def request_write(self, member, path, reason):
        """申请写权限：禁地直接回绝，其余进主人审批队列。"""
        p = _norm(path) if path else ''
        if not p:
            return '拒绝：路径为空'
        for d in self.deny:
            if p == d or p.startswith(d + os.sep):
                self.audit(member, 'request_write', p, 'denied', 'deny area')
                return ('拒绝：%s 属于永久禁区（密钥/配置/数据），'
                        '不开放申请，也不要用别的方式绕' % path)
        ok, _p, _why = self.check_write(member, path)
        if ok:
            return '这个路径你本来就能写，直接改就行，不用申请'
        item = config.add_request(member, str(path).strip(), reason)
        self.audit(member, 'request_write', p, 'pending', 'req #%d' % item['id'])
        return ('已提交写权限申请 #%d：%s\n理由：%s\n主人在界面上批准后你才能写。'
                % (item['id'], path, (reason or '（未写理由）')[:120]))

    def run_tool(self, member, name, args):
        # 只读工具走 30 秒缓存，避免同一轮里重复读同一个文件
        readonly = ('read_file', 'list_dir', 'search_code', 'read_image')
        key = None
        if name in readonly:
            key = self._cache_key(member, name, args)
            hit = self._cache_get(key)
            if hit is not None:
                return hit
        try:
            if name == 'read_file':
                out = self.read_file(member, args.get('path', ''))
            elif name == 'list_dir':
                out = self.list_dir(member, args.get('path', ''))
            elif name == 'search_code':
                out = self.search_code(member, args.get('path', ''),
                                       args.get('pattern', ''))
            elif name == 'write_file':
                out = self.write_file(member, args.get('path', ''),
                                      args.get('content', ''))
            elif name == 'apply_patch':
                out = self.apply_patch(member, args.get('path', ''),
                                       args.get('old_text', ''),
                                       args.get('new_text', ''))
            elif name == 'request_write':
                out = self.request_write(member, args.get('path', ''),
                                         args.get('reason', ''))
            elif name == 'run_command':
                out = self.run_command(member, args.get('command', ''))
            elif name == 'fetch_url':
                out = self.fetch_url(member, args.get('url', ''))
            elif name == 'web_search':
                out = self.web_search(member, args.get('query', ''))
            elif name == 'read_image':
                data_url, note = self.read_image(member, args.get('path', ''))
                out = note if data_url is None else ('__IMAGE__' + data_url)
            else:
                self.audit(member, name, '', 'denied', 'unknown tool')
                out = '没有这个工具：%s' % name
        except Exception as e:  # 任何意外都不该把服务打挂
            self.audit(member, name, str(args)[:100], 'error', str(e))
            out = '工具执行出错：%s' % e
        if key is not None:
            self._cache_put(key, out)
        return out

    # ---------- 写文件（Phase 3b） ----------
    def check_write(self, member, path):
        p0 = _norm(path) if path else ''
        for ap in config.once_allowed_paths():
            nap = _norm(ap)
            if p0 == nap or p0.startswith(nap + os.sep):
                return True, p0, '一次性授权'
        if not path or not str(path).strip():
            return False, '', '空路径'
        p = _norm(path)
        for d in self.deny:
            if p == d or p.startswith(d + os.sep):
                return False, p, '命中禁地'
        for w in self.write_roots:
            if p.startswith(w + os.sep) or p == w:
                return True, p, ''
        return False, p, '不在可写目录内'

    def write_file(self, member, path, content):
        ok, p, why = self.check_write(member, path)
        if not ok:
            self.audit(member, 'write_file', path, 'denied', why)
            return ('拒绝写入：%s（%s）。你只能在授权的可写目录里写文件。'
                    % (path, why))
        conflict = self._conflict(p, path)
        if conflict:
            self.audit(member, 'write_file', p, 'denied', 'version conflict')
            return conflict
        if not isinstance(content, str):
            return '拒绝：content 必须是字符串'
        data = content.encode('utf-8')
        if len(data) > MAX_FILE_BYTES:
            self.audit(member, 'write_file', p, 'denied', 'too large')
            return '拒绝：内容超过 %d KB 上限' % (MAX_FILE_BYTES // 1024)

        old = None
        backup = ''
        if os.path.exists(p):
            try:
                with open(p, encoding='utf-8', errors='replace') as f:
                    old = f.read()
            except OSError:
                old = None
            if old is not None:
                backup = p + '.bak_' + time.strftime('%Y%m%d_%H%M%S')
                try:
                    with open(backup, 'w', encoding='utf-8') as f:
                        f.write(old)
                except OSError as e:
                    self.audit(member, 'write_file', p, 'error', 'backup: %s' % e)
                    return '拒绝：原文件备份失败（%s），不敢覆盖' % e

        os.makedirs(os.path.dirname(p) or '.', exist_ok=True)
        with open(p, 'w', encoding='utf-8', newline='\n') as f:
            f.write(content)

        added, removed = _diff_stat(old, content)
        note = '新增 %d 行 / 删除 %d 行' % (added, removed)
        if backup:
            note += '，备份 %s' % os.path.basename(backup)
        self.audit(member, 'write_file', p, 'ok', note)
        self._remember(p)
        self._cache_clear()
        config.consume_once(p)
        return '已写入 %s（%s）' % (path, note)

    def apply_patch(self, member, path, old_text, new_text):
        """局部替换：只在文件里出现一次 old_text 时生效。"""
        ok, p, why = self.check_write(member, path)
        if not ok:
            self.audit(member, 'apply_patch', path, 'denied', why)
            return '拒绝：%s（%s）' % (path, why)
        conflict = self._conflict(p, path)
        if conflict:
            self.audit(member, 'apply_patch', p, 'denied', 'version conflict')
            return conflict
        if not os.path.isfile(p):
            return '文件不存在：%s（先用 write_file 创建）' % path
        if not old_text:
            return '拒绝：old_text 不能为空'
        with open(p, encoding='utf-8', errors='replace') as f:
            src = f.read()
        n = src.count(old_text)
        if n == 0:
            self.audit(member, 'apply_patch', p, 'denied', 'old_text not found')
            return '拒绝：文件里找不到这段原文，先 read_file 确认最新内容'
        if n > 1:
            self.audit(member, 'apply_patch', p, 'denied', 'old_text x%d' % n)
            return '拒绝：这段原文在文件里出现 %d 次，加长到唯一片段再试' % n
        new_src = src.replace(old_text, new_text, 1)
        backup = p + '.bak_' + time.strftime('%Y%m%d_%H%M%S')
        try:
            with open(backup, 'w', encoding='utf-8') as f:
                f.write(src)
            with open(p, 'w', encoding='utf-8', newline='\n') as f:
                f.write(new_src)
        except OSError as e:
            self.audit(member, 'apply_patch', p, 'error', str(e))
            return '写入失败：%s' % e
        added, removed = _diff_stat(src, new_src)
        note = '新增 %d 行 / 删除 %d 行，备份 %s' % (
            added, removed, os.path.basename(backup))
        self.audit(member, 'apply_patch', p, 'ok', note)
        self._remember(p)
        self._cache_clear()
        return '已局部修改 %s（%s）' % (path, note)

    # ---------- 联网（Phase 3c） ----------
    def _net_allowed(self):
        return self.net_enabled

    def fetch_url(self, member, url):
        if not self._net_allowed():
            self.audit(member, 'fetch_url', url, 'denied', 'net disabled')
            return '拒绝：联网功能已关闭'
        err = _ssrf_guard(url)
        if err:
            self.audit(member, 'fetch_url', url, 'denied', err)
            return '拒绝：%s' % err
        # B站视频：走 API 拿结构化信息（页面本身是 JS 渲染，抓不到正文）
        bili = bilibili_info(url)
        if bili is not None:
            self.audit(member, 'fetch_url', url, 'ok', 'bilibili api')
            return bili
        try:
            text = _curl_get(url, timeout=25, limit=400 * 1024)
        except Exception as e:
            self.audit(member, 'fetch_url', url, 'error', str(e)[:120])
            return '抓取失败：%s' % e
        text = _html_to_text(text)
        self.audit(member, 'fetch_url', url, 'ok', '%d 字符' % len(text))
        return ('URL: %s\n%s' % (url, text[:20000]))

    def read_image(self, member, path):
        """读本地图片，返回 (data_url, 说明)。只给有视觉能力的成员用。"""
        ok, p, why = self.check(member, 'read_image', path)
        if not ok:
            self.audit(member, 'read_image', path, 'denied', why)
            return None, '拒绝：%s（%s）' % (path, why)
        if not os.path.isfile(p):
            self.audit(member, 'read_image', p, 'missing')
            return None, '文件不存在：%s' % path
        ext = os.path.splitext(p)[1].lower()
        mime = {'.png': 'image/png', '.jpg': 'image/jpeg',
                '.jpeg': 'image/jpeg', '.webp': 'image/webp',
                '.gif': 'image/gif'}.get(ext)
        if not mime:
            self.audit(member, 'read_image', p, 'denied', 'not image')
            return None, '拒绝：%s 不是支持的图片格式（png/jpg/webp/gif）' % path
        size = os.path.getsize(p)
        if size > 4 * 1024 * 1024:
            self.audit(member, 'read_image', p, 'denied', 'too large')
            return None, '拒绝：图片 %.1f MB，超过 4 MB 上限' % (size / 1048576)
        import base64
        with open(p, 'rb') as f:
            raw = f.read()
        data_url = 'data:%s;base64,%s' % (
            mime, base64.b64encode(raw).decode('ascii'))
        self.audit(member, 'read_image', p, 'ok', '%d bytes' % size)
        return data_url, '图片已读取：%s（%d KB）' % (path, size // 1024)

    def web_search(self, member, query):
        if not self._net_allowed():
            self.audit(member, 'web_search', query, 'denied', 'net disabled')
            return '拒绝：联网功能已关闭'
        query = (query or '').strip()
        if not query or len(query) > 120:
            return '拒绝：搜索词为空或过长'
        try:
            from urllib.parse import quote
            url = 'https://html.duckduckgo.com/html/?q=' + quote(query)
            html = _curl_get(url, timeout=25, limit=400 * 1024)
        except Exception as e:
            self.audit(member, 'web_search', query, 'error', str(e)[:120])
            return '搜索失败：%s' % e
        hits = _parse_ddg(html)
        self.audit(member, 'web_search', query, 'ok', '%d 条' % len(hits))
        if not hits:
            return '没有搜到结果（或页面结构变了）'
        lines = ['%d. %s\n   %s' % (i + 1, t, u) for i, (t, u) in enumerate(hits)]
        return '搜索「%s」结果：\n%s' % (query, '\n'.join(lines))


# ---------------- 辅助 ----------------

def _diff_stat(old, new):
    if old is None:
        return (len(new.splitlines()), 0)
    import difflib
    added = removed = 0
    for line in difflib.unified_diff(old.splitlines(), new.splitlines(),
                                     lineterm='', n=0):
        if line.startswith('+') and not line.startswith('+++'):
            added += 1
        elif line.startswith('-') and not line.startswith('---'):
            removed += 1
    return added, removed


def _ssrf_guard(url):
    from urllib.parse import urlparse
    import ipaddress
    p = urlparse(url or '')
    if p.scheme not in ('http', 'https'):
        return '只支持 http/https'
    host = (p.hostname or '').lower()
    if not host:
        return 'URL 没有主机名'
    if host in ('localhost',) or host.endswith('.local'):
        return '禁止访问本机/内网'
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            return '禁止访问内网地址'
    except ValueError:
        pass  # 域名，放行（DNS 解析到内网的情况由上游负责）
    return ''


def _curl_get(url, timeout=25, limit=400 * 1024):
    import subprocess
    curl = shutil.which('curl.exe') or shutil.which('curl')
    if not curl:
        raise RuntimeError('系统没有 curl')
    args = [curl, '-sL', '--max-time', str(int(timeout)),
            '-A', ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                   'AppleWebKit/537.36 (KHTML, like Gecko) '
                   'Chrome/131.0.0.0 Safari/537.36'),
            '--compressed', url]
    proc = subprocess.run(args, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=timeout + 10)
    raw = proc.stdout[:limit]
    return raw.decode('utf-8', errors='replace')


def _html_to_text(html):
    import re
    s = re.sub(r'(?is)<(script|style|noscript)[^>]*>.*?</\1>', ' ', html)
    s = re.sub(r'(?s)<[^>]+>', ' ', s)
    s = (s.replace('&nbsp;', ' ').replace('&amp;', '&')
         .replace('&lt;', '<').replace('&gt;', '>').replace('&quot;', '"'))
    s = re.sub(r'[ \t\r\f\v]+', ' ', s)
    s = re.sub(r'\n\s*\n+', '\n', s)
    return s.strip()


def _parse_ddg(html):
    import re
    from urllib.parse import unquote
    out = []
    for m in re.finditer(
            r'<a[^>]+class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
            html, re.S):
        href, title = m.group(1), re.sub(r'(?s)<[^>]+>', '', m.group(2))
        title = _html_to_text(title)
        if 'uddg=' in href:
            try:
                href = unquote(href.split('uddg=')[1].split('&')[0])
            except Exception:
                pass
        if title:
            out.append((title[:80], href[:120]))
        if len(out) >= 6:
            break
    return out


def _bili_bvid(url):
    import re
    m = re.search(r'(BV[0-9A-Za-z]{10})', url or '')
    if m:
        return m.group(1)
    m = re.search(r'av(\d+)', url or '')
    return ('av' + m.group(1)) if m else None


def bilibili_info(url):
    """B站视频页：用公开 API 取标题/简介/统计/分P，失败返回 None。"""
    vid = _bili_bvid(url)
    if not vid:
        return None
    import json as _json
    key = 'bvid' if vid.startswith('BV') else 'aid'
    val = vid if vid.startswith('BV') else vid[2:]
    api = ('https://api.bilibili.com/x/web-interface/view?%s=%s' % (key, val))
    try:
        raw = _curl_get(api, timeout=20, limit=200 * 1024)
        j = _json.loads(raw)
    except Exception:
        return None
    if j.get('code') != 0:
        return None
    d = j.get('data') or {}
    pages = d.get('pages') or []
    stat = d.get('stat') or {}
    lines = [
        '【B站视频信息 · 来自公开 API，非视频内容本身】',
        '标题：%s' % d.get('title', ''),
        'UP主：%s' % ((d.get('owner') or {}).get('name', '')),
        '时长：%d 秒' % (d.get('duration', 0)),
        '播放：%s  弹幕：%s  点赞：%s' % (
            stat.get('view'), stat.get('danmaku'), stat.get('like')),
        '发布时间：%s' % d.get('pubdate', ''),
        '简介：%s' % (d.get('desc') or '')[:1200],
    ]
    if pages and len(pages) > 1:
        lines.append('分P（%d）：' % len(pages))
        for p in pages[:15]:
            lines.append('  P%d %s' % (p.get('page'), p.get('part')))
    lines.append('注意：看不到画面和声音，只能基于以上文字讨论。')
    return '\n'.join(lines)


def _split(v):
    if not v:
        return []
    if isinstance(v, (list, tuple)):
        return [str(x) for x in v]
    return [x.strip() for x in str(v).split(',') if x.strip()]


def _expand(p):
    """支持 {root} 占位符 → 应用目录，方便整个文件夹搬到别的路径。"""
    return str(p).replace('{root}', config.FAMILY).replace(
        '{family}', config.FAMILY)
