# -*- coding: utf-8 -*-
"""adapters：六个成员的 OpenAI 兼容统一调用。只用标准库。"""
import json
import shutil
import subprocess
import time
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor

import config

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36')

# 中转站对 Python urllib 的 TLS 指纹不友好（间歇 502），优先用系统 curl
CURL = shutil.which('curl.exe') or shutil.which('curl')


def _get_json(url, key, timeout=20):
    """GET 一个 JSON（用于拉模型列表）。同样优先走 curl。"""
    if CURL:
        args = [CURL, '-s', '--max-time', str(timeout), url,
                '-H', 'Authorization: Bearer ' + key,
                '-H', 'Accept: application/json']
        proc = subprocess.run(args, capture_output=True, timeout=timeout + 10)
        raw = proc.stdout.decode('utf-8', errors='replace')
    else:
        req = urllib.request.Request(url, headers={
            'Authorization': 'Bearer ' + key, 'Accept': 'application/json'})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode('utf-8', errors='replace')
    try:
        return json.loads(raw)
    except ValueError:
        raise RuntimeError((raw or '空响应')[:120])


def _post_json(url, payload, key, timeout):
    data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    if CURL:
        return _post_curl(url, data, key, timeout)
    return _post_urllib(url, data, key, timeout)


def _post_curl(url, data, key, timeout):
    args = [
        CURL, '-s', '-X', 'POST', url,
        '-H', 'Content-Type: application/json',
        '-H', 'Authorization: Bearer ' + key,
        '-H', 'User-Agent: ' + UA,
        '--max-time', str(int(timeout)),
        '--data-binary', '@-',
        '-w', '\n__HTTP__%{http_code}',
    ]
    proc = subprocess.run(args, input=data, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=timeout + 15)
    out = proc.stdout.decode('utf-8', errors='replace')
    if '__HTTP__' not in out:
        raise RuntimeError('curl 连接失败: %s'
                           % proc.stderr.decode('utf-8', errors='replace')[:160])
    body, _, code = out.rpartition('__HTTP__')
    code = code.strip()
    if code != '200':
        raise urllib.error.HTTPError(
            url, int(code) if code.isdigit() else 0,
            (body or code)[:400], None, None)
    return json.loads(body)


def _post_urllib(url, data, key, timeout):
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            'Content-Type': 'application/json',
            'Authorization': 'Bearer ' + key,
            'User-Agent': UA,
            'Accept': 'application/json',
        },
        method='POST',
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8'))


def chat(member, context_text, max_tokens, temperature=0.9, memory=None):
    """一次发言。返回 {'ok': bool, 'text': str, 'tokens': int, 'error': str}"""
    settings = config.load_settings()
    key = config.load_credential(member['key_env'])
    if not key:
        return {'ok': False, 'text': '', 'tokens': 0,
                'error': '缺少密钥 %s' % member['key_env']}

    url = member['base_url'].rstrip('/') + '/chat/completions'
    if memory is None:
        memory = config.load_memory(member['id'])
    payload = {
        'model': member['model'],
        'messages': [
            {'role': 'system',
             'content': config.build_system_prompt(member, memory)},
            {'role': 'user', 'content': context_text},
        ],
        'max_tokens': max_tokens,
        'temperature': temperature,
        'stream': False,
    }
    # 推理等级：由成员配置决定（off 表示不发这个参数）
    _eff = config.member_effort(member)
    if _eff and _eff != 'off':
        payload['reasoning_effort'] = _eff

    last_err = ''
    for attempt in range(2):
        try:
            resp = _post_json(
                url, payload, key, settings.get('timeout_seconds', 120))
            usage = resp.get('usage') or {}
            text = resp['choices'][0]['message'].get('content') or ''
            tokens = usage.get('total_tokens', 0)
            if not text.strip() and attempt == 0:
                # 推理模型的思考把输出预算吃光了：加预算重试一次
                payload['max_tokens'] = min(payload['max_tokens'] * 2, 4000)
                continue
            return {'ok': True, 'text': text.strip(), 'tokens': tokens,
                    'cache_hit': cache_hit_of(usage), 'error': ''}
        except urllib.error.HTTPError as e:
            try:
                body = e.read().decode('utf-8', errors='replace')
            except Exception:
                body = ''
            last_err = 'HTTP %s %s' % (e.code, body[:200])
            _log_api_error('chat', e.code, body, payload)
            if attempt == 0 and 'reasoning_effort' in payload:
                payload.pop('reasoning_effort')  # 不支持就裸调重试
                continue
            # 某些模型不接受自定义 temperature（如 claude-fable 系列）
            if attempt == 0 and 'temperature' in payload and (
                    'temperature' in body.lower() or e.code == 400):
                payload.pop('temperature', None)
                continue
            # 5xx 多半是上游抖动，等一下重试一次
            if attempt == 0 and e.code >= 500:
                time.sleep(3)
                continue
            break
        except Exception as e:  # 超时/网络
            last_err = '%s: %s' % (type(e).__name__, str(e)[:200])
            break
    return {'ok': False, 'text': '', 'tokens': 0, 'error': last_err}


def review_once(member, system_prompt, brief, max_tokens, timeout):
    """Send a single isolated review request using the existing provider transport."""
    key = config.load_credential(member['key_env'])
    if not key:
        return {'error': '通道缺少 API Key'}
    payload = {
        'model': member['model'],
        'messages': [
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': brief},
        ],
        'max_tokens': max_tokens,
        'stream': False,
    }
    try:
        resp = _post_json(member['base_url'].rstrip('/') + '/chat/completions',
                          payload, key, timeout)
        choice = resp['choices'][0]
        content = choice['message'].get('content')
        text = content.strip() if isinstance(content, str) else ''
        tokens = (resp.get('usage') or {}).get('total_tokens')
        result = {'tokens': tokens if type(tokens) is int and tokens >= 0 else None}
        if not text:
            return {**result, 'error': '输出额度用完，未收到正文' if choice.get('finish_reason') == 'length'
                    else '通道未返回评审正文'}
        return {**result, 'text': text[:12000],
                'truncated': choice.get('finish_reason') == 'length' or len(text) > 12000}
    except urllib.error.HTTPError as exc:
        return {'error': '通道请求失败（HTTP %s）' % exc.code}
    except (TimeoutError, subprocess.TimeoutExpired):
        return {'error': '通道请求超时'}
    except Exception:
        return {'error': '通道连接失败或返回格式不兼容'}


def _log_api_error(tag, code, body, payload=None):
    """把上游的 4xx/5xx 原文落到 data/logs/api-errors.log，方便定位。"""
    try:
        import os
        base = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            'data', 'logs')
        os.makedirs(base, exist_ok=True)
        rec = {
            'ts': time.strftime('%Y-%m-%d %H:%M:%S'),
            'tag': tag,
            'code': code,
            'body': (body or '')[:2000],
        }
        if payload:
            msgs = payload.get('messages') or []
            rec['model'] = payload.get('model')
            rec['n_messages'] = len(msgs)
            rec['payload_keys'] = sorted(payload.keys())
            rec['tail_roles'] = [m.get('role') for m in msgs[-10:]]
            rec['has_tools'] = bool(payload.get('tools'))
        with open(os.path.join(base, 'api-errors.log'), 'a',
                  encoding='utf-8') as f:
            f.write(json.dumps(rec, ensure_ascii=False) + '\n')
    except Exception:
        pass


def _post_with_retry(url, payload, key, timeout, attempts=3):
    """5xx / 429 / 连接抖动自动重试；其他 4xx 直接抛。"""
    last = None
    for i in range(attempts):
        try:
            return _post_json(url, payload, key, timeout)
        except urllib.error.HTTPError as e:
            last = e
            try:
                _b = e.read().decode('utf-8', errors='replace')
            except Exception:
                _b = ''
            _log_api_error('retry#%d' % i, e.code, _b, payload)
            retryable = e.code >= 500 or e.code == 429
            if not retryable or i == attempts - 1:
                raise
            # 429 是被限流，等久一点更划算
            time.sleep(5 * (i + 1) if e.code == 429 else 2 * (i + 1))
        except Exception as e:
            last = e
            if i == attempts - 1:
                raise
            time.sleep(2 * (i + 1))
    raise last


def ping(member):
    """连通性测试：一句自我介绍。"""
    settings = config.load_settings()
    res = chat(member, '用一句话介绍你自己（15字以内）。',
               config.member_max_tokens(member, settings))
    return res


def cache_hit_of(usage):
    """各家缓存命中字段不一样，统一抽出来（拿不到就 0）。"""
    if not usage:
        return 0
    for key in ('prompt_cache_hit_tokens', 'cache_read_input_tokens'):
        v = usage.get(key)
        if isinstance(v, int):
            return v
    details = usage.get('prompt_tokens_details') or {}
    v = details.get('cached_tokens')
    return v if isinstance(v, int) else 0


# ---------------- 工具调用（Phase 3） ----------------

TOOL_SCHEMA = [
    {
        'type': 'function',
        'function': {
            'name': 'read_file',
            'description': '读取一个文本文件的内容（只读，受限目录）',
            'parameters': {
                'type': 'object',
                'properties': {'path': {'type': 'string', 'description': '文件绝对路径'}},
                'required': ['path'],
            },
        },
    },
    {
        'type': 'function',
        'function': {
            'name': 'list_dir',
            'description': '列出一个目录下的文件和子目录',
            'parameters': {
                'type': 'object',
                'properties': {'path': {'type': 'string', 'description': '目录绝对路径'}},
                'required': ['path'],
            },
        },
    },
    {
        'type': 'function',
        'function': {
            'name': 'search_code',
            'description': '在目录里按关键字搜索文本（类似 grep）',
            'parameters': {
                'type': 'object',
                'properties': {
                    'path': {'type': 'string', 'description': '搜索起始目录'},
                    'pattern': {'type': 'string', 'description': '要搜索的字面文本'},
                },
                'required': ['path', 'pattern'],
            },
        },
    },
    {
        'type': 'function',
        'function': {
            'name': 'write_file',
            'description': '把内容写入文件（会覆盖同名文件，自动备份原件）。只能写授权目录。',
            'parameters': {
                'type': 'object',
                'properties': {
                    'path': {'type': 'string', 'description': '文件绝对路径'},
                    'content': {'type': 'string', 'description': '完整文件内容'},
                },
                'required': ['path', 'content'],
            },
        },
    },
    {
        'type': 'function',
        'function': {
            'name': 'apply_patch',
            'description': '局部替换文件里的一段文字（原文必须唯一出现），比整篇覆盖安全',
            'parameters': {
                'type': 'object',
                'properties': {
                    'path': {'type': 'string', 'description': '文件绝对路径'},
                    'old_text': {'type': 'string', 'description': '要替换的原文（唯一片段）'},
                    'new_text': {'type': 'string', 'description': '替换成的新内容'},
                },
                'required': ['path', 'old_text', 'new_text'],
            },
        },
    },
    {
        'type': 'function',
        'function': {
            'name': 'fetch_url',
            'description': '抓取一个网页/接口的正文（GET），返回纯文本',
            'parameters': {
                'type': 'object',
                'properties': {'url': {'type': 'string', 'description': 'http(s) 地址'}},
                'required': ['url'],
            },
        },
    },
    {
        'type': 'function',
        'function': {
            'name': 'web_search',
            'description': '联网搜索（Bing/搜狗），返回标题和链接',
            'parameters': {
                'type': 'object',
                'properties': {'query': {'type': 'string', 'description': '搜索词'}},
                'required': ['query'],
            },
        },
    },
    {
        'type': 'function',
        'function': {
            'name': 'shop_search',
            'description': ('搜商品：给关键词，返回苏宁易购上真实在售的商品标题和链接'
                            '（京东/淘宝要登录，抓不到；价格需点开链接看）'),
            'parameters': {
                'type': 'object',
                'properties': {
                    'query': {'type': 'string', 'description': '商品关键词，例如 罗技G304'},
                },
                'required': ['query'],
            },
        },
    },
    {
        'type': 'function',
        'function': {
            'name': 'read_image',
            'description': '读取一张本地图片（png/jpg/webp/gif，≤4MB），之后你就能看到它',
            'parameters': {
                'type': 'object',
                'properties': {'path': {'type': 'string', 'description': '图片绝对路径'}},
                'required': ['path'],
            },
        },
    },
    {
        'type': 'function',
        'function': {
            'name': 'task_list',
            'description': '查看共享任务板上的未完成任务',
            'parameters': {'type': 'object', 'properties': {}},
        },
    },
    {
        'type': 'function',
        'function': {
            'name': 'task_add',
            'description': '新建一个任务并把自己设为负责人',
            'parameters': {
                'type': 'object',
                'properties': {
                    'title': {'type': 'string', 'description': '任务标题'},
                    'detail': {'type': 'string', 'description': '要做什么'},
                    'files': {'type': 'string',
                              'description': '会改动的文件路径，逗号分隔（可选）'},
                },
                'required': ['title'],
            },
        },
    },
    {
        'type': 'function',
        'function': {
            'name': 'task_claim',
            'description': '认领一个任务（如果和别人的任务撞文件会收到警告）',
            'parameters': {
                'type': 'object',
                'properties': {'id': {'type': 'string', 'description': '任务编号'}},
                'required': ['id'],
            },
        },
    },
    {
        'type': 'function',
        'function': {
            'name': 'task_complete',
            'description': '把自己负责的任务标记完成',
            'parameters': {
                'type': 'object',
                'properties': {'id': {'type': 'string', 'description': '任务编号'}},
                'required': ['id'],
            },
        },
    },
    {
        'type': 'function',
        'function': {
            'name': 'task_release',
            'description': '放弃任务，放回待认领',
            'parameters': {
                'type': 'object',
                'properties': {'id': {'type': 'string', 'description': '任务编号'}},
                'required': ['id'],
            },
        },
    },
    {
        'type': 'function',
        'function': {
            'name': 'memory_note',
            'description': '把一件值得长期记住的事写进你的要点（比如主人的偏好、约定、结论）',
            'parameters': {
                'type': 'object',
                'properties': {
                    'text': {'type': 'string', 'description': '要记住的一句话'},
                },
                'required': ['text'],
            },
        },
    },
    {
        'type': 'function',
        'function': {
            'name': 'run_command',
            'description': '在可写目录里执行一条命令验证结果（默认由主人关闭；只在 work 目录、有超时、输出有上限）',
            'parameters': {
                'type': 'object',
                'properties': {
                    'command': {'type': 'string', 'description': '要执行的命令'},
                },
                'required': ['command'],
            },
        },
    },
    {
        'type': 'function',
        'function': {
            'name': 'request_write',
            'description': '申请写入某个路径的权限（写入被拒时用；由主人审批）',
            'parameters': {
                'type': 'object',
                'properties': {
                    'path': {'type': 'string', 'description': '想写的文件路径'},
                    'reason': {'type': 'string', 'description': '为什么需要写它'},
                },
                'required': ['path', 'reason'],
            },
        },
    },
]
TOOL_HINT = (
    '\n【工具】你可以用这些工具干活：\n'
    '· read_file / list_dir / search_code —— 读文件、列目录、搜代码（只读）\n'
    '· write_file —— 写文件（只能写授权目录，覆盖前自动备份）\n'
    '· fetch_url / web_search —— 抓网页、联网搜索\n'
    '看不到的内容必须靠工具去查，不要凭空猜。越界会被网关拒绝并记审计。\n'
    '你最多有 6 轮工具调用；每轮可并行提多个请求，'
    '第 5 轮左右就要收尾给结论，别把额度全花在翻文件上。\n'
)

# 运行时侦测到「带 tools 会 502」的成员，本次进程内降级为纯聊天
_NO_TOOLS_RUNTIME = set()

# 运行时侦测到「不接受 temperature」的成员（claude-sonnet-5 等已弃用该参数）
_NO_TEMP_RUNTIME = set()


def chat_tools(member, context_text, max_tokens, gateway,
               temperature=0.9, max_rounds=6, memory=None, board=None,
               images=None):
    """主模型失败时自动切备用模型。返回里带 model_used / fallback_from。"""
    res = _chat_tools_once(member, context_text, max_tokens, gateway,
                           temperature, max_rounds, memory, board, images)
    res.setdefault('model_used', member['model'])
    if res.get('ok'):
        return res
    for fb in config.member_fallbacks(member):
        alt = dict(member)
        alt['model'] = fb
        r2 = _chat_tools_once(alt, context_text, max_tokens, gateway,
                              temperature, max_rounds, memory, board, images)
        if r2.get('ok'):
            r2['model_used'] = fb
            r2['fallback_from'] = member['model']
            r2.setdefault('cache_hit', 0)
            return r2
    return res


def _chat_tools_once(member, context_text, max_tokens, gateway,
                     temperature=0.9, max_rounds=6, memory=None, board=None,
                     images=None):
    """单模型带工具的一次发言。"""
    # 已知不支持工具 / 运行时侦测到不支持 → 直接走纯聊天
    if member.get('no_tools') or member['id'] in _NO_TOOLS_RUNTIME:
        r = chat(member, context_text, max_tokens, temperature, memory)
        r['events'] = []
        return r

    settings = config.load_settings()
    key = config.load_credential(member['key_env'])
    events = []
    if not key:
        return {'ok': False, 'text': '', 'tokens': 0, 'events': events,
                'error': '缺少密钥 %s' % member['key_env']}

    url = member['base_url'].rstrip('/') + '/chat/completions'
    if memory is None:
        memory = config.load_memory(member['id'])
    roots = getattr(gateway, 'read_roots_raw', [])
    shell_on = bool(getattr(gateway, 'shell_enabled', False))
    # 命令执行只在主人打开时下发给模型（关着就不给这个工具，免得它反复试）
    tools = [t for t in TOOL_SCHEMA
             if t['function']['name'] != 'run_command' or shell_on]
    if not member.get('vision'):
        tools = [t for t in tools if t['function']['name'] != 'read_image']
    hint = TOOL_HINT + '\n【被授权的目录（必须用这些绝对路径，不要猜）】\n' + \
        '\n'.join('- ' + r for r in roots if r) + '\n'
    if board is not None:
        hint += board.brief()
    user_content = context_text
    if images and member.get('vision'):
        parts = [{'type': 'text', 'text': context_text}]
        for data_url in images:
            parts.append({'type': 'image_url',
                          'image_url': {'url': data_url}})
        user_content = parts
    elif images:
        hint_note = '\n\n（主人这条消息带了图片，但你看不了图，' \
                    '只能说你看不到，别猜图里是什么）'
        user_content = context_text + hint_note
    messages = [
        {'role': 'system',
         'content': config.build_system_prompt(member, memory, hint, shell=shell_on)},
        {'role': 'user', 'content': user_content},
    ]
    tokens = 0
    cache_hit = 0
    trunc_retry = 0
    pending_images = []

    for round_no in range(max_rounds):
        payload = {
            'model': member['model'],
            'messages': messages,
            'tools': tools,
            'tool_choice': 'auto',
            'max_tokens': max_tokens,
            'stream': False,
        }
        # 已知不吃 temperature 的模型就别再发，省掉一次必然 400 的往返
        if member['id'] not in _NO_TEMP_RUNTIME \
                and member.get('provider') != 'enderclaude':
            payload['temperature'] = temperature
        _eff = config.member_effort(member)
        if _eff and _eff != 'off':
            payload['reasoning_effort'] = _eff
        try:
            resp = _post_with_retry(url, payload, key,
                                    settings.get('timeout_seconds', 120))
        except urllib.error.HTTPError as e:
            body = ''
            try:
                body = e.read().decode('utf-8', errors='replace')[:200]
            except Exception:
                pass
            _log_api_error('tools:' + str(member.get('id')), e.code, body, payload)
            # 带 tools 被 5xx 拒 → 该成员本进程内降级为纯聊天
            if e.code >= 500 and 'tools' in payload:
                _NO_TOOLS_RUNTIME.add(member['id'])
                payload.pop('tools', None)
                payload.pop('tool_choice', None)
                try:
                    resp = _post_with_retry(url, payload, key,
                                            settings.get('timeout_seconds', 120))
                except Exception as e2:
                    return {'ok': False, 'text': '', 'tokens': tokens,
                            'events': events, 'error': str(e2)[:200]}
                j2 = resp
                tokens += (j2.get('usage') or {}).get('total_tokens', 0)
                events.append({'tool': '无工具模式', 'arg': '', 'ok': False})
                return {'ok': True,
                        'text': (j2['choices'][0]['message'].get('content') or '').strip(),
                        'tokens': tokens, 'events': events, 'error': ''}
            # 400 时先去掉 temperature 重试：claude-sonnet-5 这类模型已弃用该参数，
            # 但中转站有时返回空 body，所以不能只靠 body 里有没有 "temperature" 来判断
            if 'temperature' in payload and (
                    e.code == 400 or 'temperature' in body.lower()):
                payload.pop('temperature', None)
                try:
                    resp = _post_json(url, payload, key,
                                      settings.get('timeout_seconds', 120))
                    # 去掉就能成功 → 记住，之后不再发这个参数
                    _NO_TEMP_RUNTIME.add(member['id'])
                except Exception as e2:
                    return {'ok': False, 'text': '', 'tokens': tokens,
                            'events': events, 'error': str(e2)[:200]}
            else:
                return {'ok': False, 'text': '', 'tokens': tokens,
                        'events': events, 'error': 'HTTP %s %s' % (e.code, body)}
        except Exception as e:
            return {'ok': False, 'text': '', 'tokens': tokens,
                    'events': events, 'error': str(e)[:200]}

        usage = resp.get('usage') or {}
        tokens += usage.get('total_tokens', 0)
        cache_hit += cache_hit_of(usage)
        msg = resp['choices'][0]['message']
        calls = msg.get('tool_calls') or []
        finish = (resp['choices'][0] or {}).get('finish_reason') or ''
        # 被输出预算截断：翻倍预算重试一次/两次，别把半句话当结论
        if not calls and finish == 'length' and max_tokens < 4000 \
                and trunc_retry < 2:
            max_tokens = min(max_tokens * 2, 4000)   # 下一轮重建 payload 时会用新值
            trunc_retry += 1
            continue
        if calls:
            messages.append({
                'role': 'assistant',
                'content': msg.get('content') or '',
                'tool_calls': calls,
            })

            def run_one(tc):
                fn = tc.get('function') or {}
                name = fn.get('name') or ''
                try:
                    args = json.loads(fn.get('arguments') or '{}')
                except Exception:
                    args = {}
                if name == 'memory_note':
                    config.append_point(member['id'], args.get('text', ''))
                    result = '已记进长期要点：' + str(args.get('text', ''))[:80]
                elif board is not None and name.startswith('task_'):
                    result = board.handle(member.get('name', member['id']),
                                          name, args)
                else:
                    result = gateway.run_tool(member['id'], name, args)
                return tc, name, args, result

            # 同一轮的多个工具调用并行执行（tools 里已做结果缓存）
            if len(calls) > 1:
                with ThreadPoolExecutor(max_workers=min(4, len(calls))) as pool:
                    results = list(pool.map(run_one, calls))
            else:
                results = [run_one(calls[0])]

            for tc, name, args, result in results:
                if result.startswith('__IMAGE__') and member.get('vision'):
                    pending_images.append(result[len('__IMAGE__'):])
                    result = '（图片已读入，下一条消息里会附加给你看）'
                events.append({
                    'tool': name,
                    'arg': (args.get('path') or args.get('pattern')
                            or args.get('query') or args.get('url') or ''),
                    'ok': not result.startswith('拒绝'),
                })
                messages.append({
                    'role': 'tool',
                    'tool_call_id': tc.get('id', ''),
                    'content': result[:20000],
                })
            if pending_images:
                parts = [{'type': 'text', 'text': '这是刚才读取的图片：'}]
                for d in pending_images:
                    parts.append({'type': 'image_url',
                                  'image_url': {'url': d}})
                messages.append({'role': 'user', 'content': parts})
                pending_images = []
            continue
        text = (msg.get('content') or '').strip()
        if finish == 'length' and text:
            text += ' …（回复被长度上限截断）'
        return {'ok': True, 'text': text, 'tokens': tokens,
                'cache_hit': cache_hit, 'events': events, 'error': ''}

    return {'ok': True, 'text': '（工具调用轮次用完了，我没给出最终结论）',
            'tokens': tokens, 'cache_hit': cache_hit,
            'events': events, 'error': ''}


if __name__ == '__main__':
    import time
    for m in config.load_members():
        t0 = time.time()
        r = ping(m)
        dt = time.time() - t0
        print('[%s] %.1fs ok=%s tok=%s %s' % (
            m['name'], dt, r['ok'], r['tokens'],
            (r['text'][:40] if r['ok'] else r['error'])))
