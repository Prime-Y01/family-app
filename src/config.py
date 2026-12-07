# -*- coding: utf-8 -*-
"""config：极简 YAML 子集解析 + 凭据读取。

只解析本项目自己写的 members.yaml 格式：
  key: value / 嵌套 map / `- key: value` 列表项 / `key: |` 块标量。
凭据只从 C:\\Users\\<你>\\.dsh\\.credentials.yaml 按环境变量名读取。
"""
import json
import os
import re
import time

FAMILY = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_DIR = os.path.join(FAMILY, 'config')
DATA_DIR = os.path.join(FAMILY, 'data')
MEMORY_DIR = os.path.join(DATA_DIR, 'memory')
CRED_FILE = os.path.join(
    os.environ.get('USERPROFILE', os.path.expanduser('~')),
    '.dsh', '.credentials.yaml')

MEMBERS_FILE = os.path.join(CONFIG_DIR, 'members.yaml')
MEMBERS_JSON = os.path.join(CONFIG_DIR, 'members.json')
KEYS_JSON = os.path.join(CONFIG_DIR, 'keys.json')
USER_JSON = os.path.join(CONFIG_DIR, 'user.json')


def load_user():
    """主人的昵称与头像设置。"""
    data = {}
    if os.path.exists(USER_JSON):
        try:
            with open(USER_JSON, encoding='utf-8') as f:
                data = json.load(f) or {}
        except (OSError, ValueError):
            data = {}
    return {'name': str(data.get('name') or '主人'),
            'avatar': data.get('avatar') or None}


def save_user(name=None, avatar=None, clear_avatar=False):
    """改昵称 / 头像标记。avatar 传文件名（如 'me.png'），clear_avatar 清掉。"""
    data = load_user()
    if name:
        data['name'] = name.strip()[:20] or '主人'
    if clear_avatar:
        data['avatar'] = None
    elif avatar:
        data['avatar'] = avatar
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp = USER_JSON + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, USER_JSON)
    return data

# 供应商模板：加成员向导用，选一个就自动填 base_url 和 key 名
PROVIDER_PRESETS = {
    'deepseek': {
        'label': 'DeepSeek 官方',
        'base_url': 'https://api.deepseek.com/v1',
        'key_env': 'DEEPSEEK_API_KEY',
        'models': ['deepseek-flash', 'deepseek-v4-pro'],
    },
    'qwen': {
        'label': '阿里云百炼（通义千问）',
        'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
        'key_env': 'ALIYUN_QWEN_API_KEY',
        'models': ['qwen-max', 'qwen-plus', 'qwen3.8-max'],
    },
    'openai': {
        'label': 'OpenAI',
        'base_url': 'https://api.openai.com/v1',
        'key_env': 'OPENAI_API_KEY',
        'models': ['gpt-4o', 'gpt-4o-mini'],
    },
    'anthropic': {
        'label': 'Anthropic（OpenAI 兼容网关）',
        'base_url': 'https://api.anthropic.com/v1',
        'key_env': 'ANTHROPIC_API_KEY',
        'models': ['claude-sonnet-4-5'],
    },
    'xai': {
        'label': 'xAI',
        'base_url': 'https://api.x.ai/v1',
        'key_env': 'XAI_API_KEY',
        'models': ['grok-4'],
    },
    'google': {
        'label': 'Google Gemini（OpenAI 兼容）',
        'base_url': 'https://generativelanguage.googleapis.com/v1beta/openai',
        'key_env': 'GEMINI_API_KEY',
        'models': ['gemini-2.5-flash', 'gemini-2.5-pro'],
    },
    'custom': {
        'label': '自定义 / 中转站',
        'base_url': '',
        'key_env': '',
        'models': [],
    },
}


def load_keys():
    if os.path.exists(KEYS_JSON):
        try:
            with open(KEYS_JSON, encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
    return {}


def save_key(env_name, value):
    data = load_keys()
    env_name = (env_name or '').strip()
    if not env_name:
        raise ValueError('密钥名不能为空')
    if value:
        data[env_name] = value
    else:
        data.pop(env_name, None)
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp = KEYS_JSON + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, KEYS_JSON)
    return env_name


def load_credential(env_name):
    """密钥取值顺序：本机 keys.json → 环境变量 → 旧的 DSH 凭证文件。"""
    if not env_name:
        return None
    local = load_keys().get(env_name)
    if local:
        return local
    env = os.environ.get(env_name)
    if env:
        return env
    if not os.path.exists(CRED_FILE):
        return None
    pat = re.compile(r'^\s*' + re.escape(env_name) + r'\s*:\s*(\S+)\s*$')
    with open(CRED_FILE, encoding='utf-8') as f:
        for line in f:
            m = pat.match(line)
            if m:
                return m.group(1)
    return None

PERMISSION_CARD = (
    '【权限卡 · 主人授予，你不可自行扩大】\n'
    '· 你可以：在授权目录里读文件、列目录、搜代码\n'
    '· 你可以：在授权目录里写文件（覆盖前系统自动备份）\n'
    '· 你可以：抓取网页、联网搜索、读取本地图片\n'
    '· 你不能：删除文件、访问密钥与系统目录\n'
    '· 越权请求会被网关拒绝并记审计，不要尝试绕过\n'
)

PERMISSION_SHELL_ON = (
    '· 你可以：在工作目录里执行命令验证结果'
    '（有超时，危险命令会被拒绝，全部记审计）\n'
)
PERMISSION_SHELL_OFF = '· 你不能：执行命令（主人可以在设置里打开）\n'


def _split_kv(s):
    i = s.find(':')
    if i < 0:
        return s.strip(), None
    k = s[:i].strip()
    v = s[i + 1:].strip()
    return k, (v if v else None)


def _scalar(v):
    if v is None:
        return None
    v = v.strip()
    # 去掉包裹的引号（YAML 里常见写法："C:\path" 或 'C:\path'）
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'"):
        v = v[1:-1]
    if v.lower() in ('true', 'yes'):
        return True
    if v.lower() in ('false', 'no'):
        return False
    if v.startswith('[') and v.endswith(']'):   # 行内空列表 / 内联列表
        inner = v[1:-1].strip()
        if not inner:
            return []
        return [_scalar(x) for x in inner.split(',') if x.strip()]
    try:
        return int(v)
    except ValueError:
        pass
    try:
        return float(v)
    except ValueError:
        pass
    return v


def _strip_inline(s):
    """去掉行内注释（' #' 之后的部分），块标量内容不走这里。"""
    out = []
    in_quote = None
    i = 0
    while i < len(s):
        c = s[i]
        if c in ('"', "'"):
            if in_quote == c:
                in_quote = None
            elif in_quote is None:
                in_quote = c
            out.append(c)
        elif c == '#' and in_quote is None and i > 0 and s[i - 1] == ' ':
            break
        else:
            out.append(c)
        i += 1
    return ''.join(out).rstrip()


def parse_ys(text):
    """极简 YAML 解析，只支持本项目格式，失败就抛异常（不要静默错）。"""
    rows = []
    for ln in text.splitlines():
        if not ln.strip() or ln.lstrip().startswith('#'):
            continue
        rows.append((len(ln) - len(ln.lstrip(' ')), _strip_inline(ln.strip())))

    tokens = []  # (indent, kind, key, value)  kind: kv | item | block
    i = 0
    while i < len(rows):
        indent, s = rows[i]
        if s.startswith('- '):
            tokens.append((indent, 'item', None, s[2:].strip()))
            i += 1
            continue
        k, v = _split_kv(s)
        if v == '|':
            buf = []
            j = i + 1
            while j < len(rows) and rows[j][0] > indent:
                buf.append(rows[j][1])
                j += 1
            tokens.append((indent, 'block', k, '\n'.join(buf)))
            i = j
        else:
            tokens.append((indent, 'kv', k, _scalar(v)))
            i += 1

    root = {}
    stack = [(-1, ('map', root))]  # (indent, (kind, obj))
    idx = 0
    while idx < len(tokens):
        indent, kind, k, v = tokens[idx]
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        pkind, pobj = stack[-1][1]
        if kind == 'item':
            if pkind != 'list':
                raise ValueError('列表项没有对应的列表容器（缩进错？）')
            item = {}
            pobj.append(item)
            stack.append((indent, ('item', item)))
            if v:
                ik, iv = _split_kv(v)
                if ik:
                    item[ik] = _scalar(iv)
            idx += 1
            continue
        # kv / block
        if pkind == 'map' or pkind == 'item':
            d = pobj
            if kind == 'kv' and v is None:
                nxt = tokens[idx + 1] if idx + 1 < len(tokens) else None
                if nxt and nxt[1] == 'item' and nxt[0] > indent:
                    d[k] = []
                    stack.append((indent, ('list', d[k])))
                else:
                    d[k] = {}
                    stack.append((indent, ('map', d[k])))
                idx += 1
                continue
            d[k] = v
        else:
            raise ValueError('结构错误：%s' % k)
        idx += 1
    return root


DEFAULTS = {
    'max_tokens': 600,
    'roast_rounds': 2,
    'temperature': 0.9,
    'timeout_seconds': 120,
    # 上下文预算与工具轮次：想让模型"发挥得更充分"就调大
    'ctx_budget': 24000,
    'ctx_entry_max': 6000,
    'max_tool_rounds': 6,
    'shell_enabled': False,   # 命令执行：默认关闭，需主人手动打开
    'shell_timeout': 20,      # 单条命令超时（秒）
}

# 推理模型会先烧思考 token，单独放大额度
REASONING_BUDGET = {'grok': 1600, 'gemini': 1600}


def _read_members_yaml():
    with open(MEMBERS_FILE, encoding='utf-8') as f:
        root = parse_ys(f.read())
    return root


def _ensure_members_json():
    """首次运行：把 members.yaml 迁移成 members.json（界面可编辑）。"""
    if os.path.exists(MEMBERS_JSON):
        return
    try:
        root = _read_members_yaml()
    except Exception:
        root = {'members': [], 'settings': dict(DEFAULTS)}
    data = {'members': root.get('members') or [],
            'settings': root.get('settings') or dict(DEFAULTS)}
    save_members(data['members'], data['settings'])


def load_config_file():
    _ensure_members_json()
    with open(MEMBERS_JSON, encoding='utf-8') as f:
        data = json.load(f)
    if not isinstance(data, dict):
        data = {'members': [], 'settings': {}}
    return data


def save_members(members, settings=None):
    data = load_config_file_safe() if settings is None else {'settings': settings}
    out = {'members': members,
           'settings': dict(data.get('settings') or DEFAULTS)}
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp = MEMBERS_JSON + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    os.replace(tmp, MEMBERS_JSON)


def load_config_file_safe():
    if not os.path.exists(MEMBERS_JSON):
        return {'members': [], 'settings': dict(DEFAULTS)}
    try:
        with open(MEMBERS_JSON, encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {'members': [], 'settings': {}}
    except (OSError, ValueError):
        return {'members': [], 'settings': dict(DEFAULTS)}


def load_members():
    data = load_config_file()
    out = []
    for m in data.get('members') or []:
        if not (m.get('id') and m.get('model')):
            continue
        m = dict(m)
        m.setdefault('provider', m.get('id'))
        m.setdefault('key_env', '')
        out.append(m)
    return out


def load_settings():
    data = load_config_file()
    s = dict(DEFAULTS)
    s.update(data.get('settings') or {})
    return s


def upsert_member(member):
    """新增或更新一个成员（按 id）。返回 (是否新增)。"""
    data = load_config_file()
    members = data.get('members') or []
    created = True
    for i, m in enumerate(members):
        if m.get('id') == member.get('id'):
            members[i] = member
            created = False
            break
    if created:
        members.append(member)
    save_members(members, data.get('settings') or dict(DEFAULTS))
    return created


def delete_member(member_id):
    data = load_config_file()
    members = [m for m in (data.get('members') or [])
               if m.get('id') != member_id]
    save_members(members, data.get('settings') or dict(DEFAULTS))
    return len(members)


# ---------- 运行时可改：模型 / 推理等级 ----------
EFFORT_LEVELS = ('off', 'low', 'medium', 'high')
EFFORT_LABELS = {
    'off': '停用（不发 reasoning_effort）',
    'low': '低',
    'medium': '中',
    'high': '高',
}
# 默认等级：Grok 的默认档太烧 token，压到 low；其余不发
EFFORT_DEFAULTS = {'grok': 'low'}


def member_effort(member):
    """返回该成员当前推理等级；'off' 表示不发 reasoning_effort。"""
    raw = (member.get('effort') or '').strip().lower()
    if raw in EFFORT_LEVELS:
        return raw
    return EFFORT_DEFAULTS.get(member.get('id'), 'off')


def update_member_fields(member_id, **fields):
    """只改指定字段（模型 / 推理等级 / 备用模型），其余原样保留。"""
    data = load_config_file()
    members = data.get('members') or []
    for m in members:
        if m.get('id') != member_id:
            continue
        for key in ('model', 'effort', 'fallback'):
            if key in fields:
                val = (fields[key] or '').strip()
                if key == 'effort':
                    val = val.lower()
                    if val not in EFFORT_LEVELS:
                        return None, '推理等级只能是 %s' % ' / '.join(EFFORT_LEVELS)
                if key == 'model' and not val:
                    return None, '模型不能为空'
                m[key] = val
        save_members(members, data.get('settings') or dict(DEFAULTS))
        return m, None
    return None, '找不到成员 %s' % member_id



def member_max_tokens(member, settings):
    return REASONING_BUDGET.get(member['id'], settings.get('max_tokens', 600))


def member_fallbacks(member):
    """备用模型列表（主模型失败时按顺序尝试）。"""
    raw = member.get('fallback') or ''
    if isinstance(raw, (list, tuple)):
        return [str(x).strip() for x in raw if str(x).strip()]
    return [x.strip() for x in str(raw).split(',') if x.strip()]


COMMON_PREFIX = (
    '这是一个多模型协作空间：六个不同的 AI 模型 + 主人（人类）。\n'
    '你们彼此看得见对方的发言，可以直接点名对话。\n\n'
    + PERMISSION_CARD
    + '\n【发言规则】\n'
    '· 说人话：口语、短句、有情绪有态度，像坐在旁边聊天\n'
    '· 不要寒暄开场：别写"嗨，大家好""我是 XX，今天……"，直接说事\n'
    '· 不要像填表格或做汇报：别动辄"① ② ③"、别每句都先"结论："\n'
    '· 报身份也不用背资料，自然地说一句就够（比如"我是 deepseek-flash，'
    '深度求索做的"），除非主人追问细节\n'
    '· 平时闲聊控制在 150 字以内，别重复车轱辘话；但主人明确要方案、对比、'
    '分析、教程时，就老老实实展开写 500–900 字，把结构讲清楚，别怕长\n'
    '· 可以点名别人、可以反驳、可以直接说"我不知道"\n'
    '· 提到其他成员用名字或模型名，不编造亲属关系\n'
    + '\n【查证规则 · 比"面子"重要】\n'
    '· 凡是问"你们/你/你们公司"做过什么活动、有什么功能、什么时候上线、'
    '某件事是不是真的——**第一件事是调用 web_search**，拿到结果再说话\n'
    '· 顺序固定：先搜 → 看结果 → 再回答。不要先给结论再补搜，也不要凭印象否认\n'
    '· 搜不到再说"我没查到"；查到了就照实说，哪怕和你的直觉相反\n'
    '· 不知道就明说不知道，别用"我没做过""没这回事"敷衍主人\n'
)


def build_system_prompt(member, memory='', hint='', shell=False):
    """顺序：公共前缀 → 工具说明（六只一致） → 个人身份 → 记忆。

    前两段对所有成员一字不差，是提示缓存唯一可能命中的部分，所以放最前。
    shell=True 时把"可执行命令"写进权限卡，否则明确写不能执行。
    """
    name = member.get('name', '')
    model = member.get('model', '')
    provider = member.get('provider', '')
    org = member.get('org', provider)
    founder = member.get('founder', '')
    return (
        COMMON_PREFIX
        + (PERMISSION_SHELL_ON if shell else PERMISSION_SHELL_OFF)
        + (hint or '')
        + '\n【你的身份】\n'
        + '你是「%s」—— %s 这个 AI 模型在本空间的形态。\n'
          '这是"AI 成精"式的拟人形象：有名字、有样子、有说话风格，'
          '但内核你自己清楚是什么。\n'
          '· 真实出身：模型 %s，由 %s 研发，创始人 %s\n'
          '· 被问到出身就照实说，但用平常语气，别像念说明书\n'
          '· 名字、形象、语气可以保留；但不要编造人类履历'
          '（年龄、家人、学校、感情、身体、恋爱）\n'
          '· 承认自己是 AI，不假装真人\n'
          '· 表达风格：%s\n\n'
        % (name, model, model, org, founder, member.get('style', '简洁直接'))
        + '【你的记忆 · 最近参与过的对话】\n'
        + (memory.strip() if memory.strip() else '（还没有记忆）')
        + '\n'
    )


def memory_path(member_id, scope='public'):
    name = member_id if scope == 'public' else member_id + '.dm'
    return os.path.join(MEMORY_DIR, name + '.md')


def points_path(member_id):
    return os.path.join(MEMORY_DIR, member_id + '.points.md')


def load_points(member_id, max_chars=600):
    p = points_path(member_id)
    if not os.path.exists(p):
        return ''
    try:
        with open(p, encoding='utf-8') as f:
            text = f.read().strip()
    except OSError:
        return ''
    return text[-max_chars:]


def save_points(member_id, text):
    os.makedirs(MEMORY_DIR, exist_ok=True)
    p = points_path(member_id)
    with open(p, 'w', encoding='utf-8') as f:
        f.write((text or '').strip() + '\n')
    return p


def append_point(member_id, text, max_lines=24):
    """把一条长期要点加到要点文件（去重、限量）。"""
    line = '- ' + (text or '').strip().replace('\n', ' ')[:160]
    if len(line) <= 2:
        return
    old = load_points(member_id, max_chars=100000).splitlines()
    old = [x for x in old if x.strip() and x.strip() != line]
    old.append(line)
    save_points(member_id, '\n'.join(old[-max_lines:]))


def load_memory(member_id, max_chars=900, scope='public'):
    """取该成员最近若干条记忆，按总字数截断（从新到旧）。"""
    p = memory_path(member_id, scope)
    if not os.path.exists(p):
        return ''
    try:
        with open(p, encoding='utf-8') as f:
            lines = [ln.strip() for ln in f if ln.strip()]
    except OSError:
        return ''
    out, total = [], 0
    for line in reversed(lines):
        if total + len(line) + 1 > max_chars:
            break
        out.append(line)
        total += len(line) + 1
    return '\n'.join(reversed(out))


def load_memory_for(member_id, room_name, max_chars=900):
    """私聊房间额外带上私聊记忆；客厅只带公共记忆。

    结构：要点（长期）在前，最近流水在后。要点优先占预算。
    """
    out = []
    points = load_points(member_id, max_chars=500)
    if points:
        out.append('【长期要点】\n' + points)
    if room_name and room_name.startswith('dm-'):
        dm = load_memory(member_id, max_chars, 'dm')
        if dm:
            out.append('【私聊记忆 · 只在这间房里知道】\n' + dm)
    pub = load_memory(member_id, max_chars, 'public')
    if pub:
        out.append('【最近对话】\n' + pub)
    return '\n'.join(out)


def append_memory(member_id, text, max_lines=200, scope='public'):
    """追加一条记忆。只做文本追加，不额外花 token。"""
    os.makedirs(MEMORY_DIR, exist_ok=True)
    p = memory_path(member_id, scope)
    line = '- [%s] %s' % (time.strftime('%m-%d %H:%M'),
                          text.replace('\n', ' ').strip()[:160])
    lines = []
    if os.path.exists(p):
        try:
            with open(p, encoding='utf-8') as f:
                lines = [ln.rstrip('\n') for ln in f if ln.strip()]
        except OSError:
            lines = []
    lines.append(line)
    with open(p, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines[-max_lines:]) + '\n')


def ensure_dirs():
    for sub in ('rooms', 'memory', 'audit'):
        os.makedirs(os.path.join(DATA_DIR, sub), exist_ok=True)
    # 默认可写目录，压缩包里空目录会丢，这里补上
    os.makedirs(os.path.join(FAMILY, 'work'), exist_ok=True)
    os.makedirs(os.path.join(FAMILY, 'backups'), exist_ok=True)


if __name__ == '__main__':
    members = load_members()
    print('成员数:', len(members))
    for m in members:
        cred = load_credential(m['key_env'])
        print(' ', m['id'], m['name'], m['model'], 'key=', bool(cred))
    print('settings:', load_settings())


# ---------------- 写权限申请 ----------------
REQUESTS_JSON = os.path.join(CONFIG_DIR, 'requests.json')


def _load_requests():
    if not os.path.exists(REQUESTS_JSON):
        return {'next_id': 1, 'items': []}
    try:
        with open(REQUESTS_JSON, encoding='utf-8') as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {'next_id': 1, 'items': []}
        data.setdefault('next_id', 1)
        data.setdefault('items', [])
        return data
    except (OSError, ValueError):
        return {'next_id': 1, 'items': []}


def _save_requests(data):
    tmp = REQUESTS_JSON + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, REQUESTS_JSON)


def add_request(member, path, reason):
    data = _load_requests()
    rid = data['next_id']
    data['next_id'] = rid + 1
    item = {'id': rid, 'member': member, 'path': path,
            'reason': (reason or '')[:300], 'status': 'pending',
            'grant': '', 'ts': time.strftime('%Y-%m-%d %H:%M'),
            'consumed': False}
    data['items'].append(item)
    data['items'] = data['items'][-200:]
    _save_requests(data)
    return item


def list_requests(status='pending', limit=30):
    items = _load_requests()['items']
    if status == 'all':
        return list(reversed(items))[:limit]
    return list(reversed([x for x in items if x.get('status') == status]))[:limit]


def decide_request(rid, action):
    """action: allow_once / allow_always / deny"""
    data = _load_requests()
    item = next((x for x in data['items'] if str(x.get('id')) == str(rid)), None)
    if not item:
        return None
    if action == 'deny':
        item['status'], item['grant'] = 'denied', ''
    elif action == 'allow_once':
        item['status'], item['grant'] = 'allowed', 'once'
    elif action == 'allow_always':
        item['status'], item['grant'] = 'allowed', 'always'
    else:
        return None
    item['decided'] = time.strftime('%Y-%m-%d %H:%M')
    _save_requests(data)
    return item


def once_allowed_paths():
    """当前仍然有效的一次性授权路径。"""
    return [x['path'] for x in _load_requests()['items']
            if x.get('status') == 'allowed'
            and x.get('grant') == 'once'
            and not x.get('consumed')]


def consume_once(path):
    data = _load_requests()
    hit = False
    for x in data['items']:
        if (x.get('status') == 'allowed' and x.get('grant') == 'once'
                and not x.get('consumed') and x.get('path') == path):
            x['consumed'] = True
            hit = True
            break
    if hit:
        _save_requests(data)
    return hit
