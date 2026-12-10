"""Single-image generation for the two supported private rooms (stdlib only)."""
import base64
import binascii
import hashlib
import http.client
import json
import os
import struct
import threading
import uuid
from urllib.parse import urlsplit

import config

GPT_URL = 'https://enderroses.zhake.win/v1/images/generations'
GPT_EDIT_URL = 'https://enderroses.zhake.win/v1/images/edits'
QWEN_URL = 'https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation'
ROUTES = {'gpt': (GPT_URL, 'GPT Image', 'gpt-image-2.5-flare'),
          'qwen': (QWEN_URL, 'ALIYUN_QWEN_API_KEY', 'qwen-image-3.0'),
          'openai': ('https://api.openai.com/v1/images/generations', 'OPENAI_API_KEY', 'gpt-image-2.5-flare')}


def member_family(member):
    mid = str(member.get('id') or '').lower()
    provider = str(member.get('provider') or mid).lower()
    if mid in ('claude', 'grok', 'gemini', 'deepseek'):
        return None
    if mid != 'qwen' and (provider in ('openai', 'gpt') or (provider == 'enderroses' and mid == 'gpt')):
        return 'gpt'
    if mid != 'gpt' and provider in ('qwen', 'aliyun-qwen'):
        return 'qwen'


def image_choices(member):
    family = member_family(member)
    choices = ('openai', 'gpt') if family == 'gpt' else ('qwen',) if family == 'qwen' else ()
    return [dict(endpoint=ROUTES[k][0], key_env=ROUTES[k][1], model=ROUTES[k][2]) for k in choices]


def selected_route(member):
    choice = member.get('image_model')
    if choice in image_choices(member):
        return next(k for k, route in ROUTES.items() if route[0] == choice['endpoint'])


def drawing_key(label):
    key = config.load_credential(label)
    return key if isinstance(key, str) and key.isascii() and key.isprintable() and not any(c.isspace() for c in key) and key else None

QWEN_RESULT_HOSTS = {'dashscope-result-sz.oss-cn-shenzhen.aliyuncs.com',
                     'dashscope-result-bj.oss-cn-beijing.aliyuncs.com'}
MAX_BYTES = 8 * 1024 * 1024
MAX_JSON = 4 * ((MAX_BYTES + 2) // 3) + 65536
MAX_REFERENCES = 3
MAX_REFERENCE_BYTES = 10 * 1024 * 1024
MAX_TOTAL_REFERENCE_BYTES = 20 * 1024 * 1024
MAX_REFERENCE_CHARS = 4 * ((MAX_REFERENCE_BYTES + 2) // 3)
# Each base64 string is padded separately. Leave room for headers and JSON.
MAX_REQUEST = 4 * ((MAX_TOTAL_REFERENCE_BYTES + 2 * MAX_REFERENCES) // 3) + 65536
# Only these MIME types may be sent as an image-to-image reference.
REFERENCE_MIMES = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp'}
# Upstream error text is never echoed: it may contain secrets, local paths,
# base64 blobs or the user's own prompt. Only fixed safe categories surface.
_SAFE_ERRORS = (
    ('moderation', '内容审核未通过'),
    ('content policy', '内容审核未通过'),
    ('content_policy', '内容审核未通过'),
    ('data inspection', '内容审核未通过'),
    ('datainspectionfailed', '内容审核未通过'),
    ('safety', '内容审核未通过'),
    ('rate limit', '上游限流'),
    ('rate_limit', '上游限流'),
    ('throttling', '上游限流'),
    ('too many requests', '上游限流'),
    ('quota', '额度不足'),
    ('insufficient', '额度不足'),
    ('invalid api key', '鉴权失败'),
    ('invalid_api_key', '鉴权失败'),
    ('invalidapikey', '鉴权失败'),
    ('unauthorized', '鉴权失败'),
    ('access denied', '鉴权失败'),
    ('accessdenied', '鉴权失败'),
    ('invalid image', '参考图不被上游接受'),
    ('image format', '参考图不被上游接受'),
    ('image size', '参考图不被上游接受'),
    ('unsupported image', '参考图不被上游接受'),
    ('image_url', '参考图不被上游接受'),
    ('invalidparameter', '请求参数被上游拒绝'),
    ('invalid parameter', '请求参数被上游拒绝'),
    ('invalid prompt', '提示词被上游拒绝'),
)


class ImageError(Exception):
    def __init__(self, text, status=400):
        super().__init__(text)
        self.status = status


def _request(url, limit, payload=None, key=None):
    # Direct HTTPS connections never follow redirects or retry the generation POST.
    parts = urlsplit(url)
    conn = http.client.HTTPSConnection(parts.hostname, timeout=180)
    try:
        path = parts.path + (('?' + parts.query) if parts.query else '')
        headers = {'User-Agent': 'FamilyApp/0.4'}
        if payload is None:
            conn.request('GET', path, headers=headers)
        else:
            headers.update({'Authorization': 'Bearer ' + key, 'Accept': 'application/json',
                            'Content-Type': 'application/json'})
            if isinstance(payload, tuple):
                headers['Content-Type'], body = payload
            else:
                body = json.dumps(payload).encode('utf-8')
            conn.request('POST', path, body, headers)
        with conn.getresponse() as response:
            if response.status != 200:
                raise ImageError('绘图服务请求失败（HTTP %d）' % response.status)
            raw = response.read(limit + 1)
            if len(raw) > limit:
                raise ImageError('绘图服务返回的数据太大')
            return raw
    finally:
        conn.close()


def _result_url(value, hosts):
    if not isinstance(value, str) or len(value) > 8192 or not value.isascii():
        raise ImageError('绘图服务返回的图片地址无效')
    parts = urlsplit(value)
    if (parts.scheme != 'https' or parts.netloc not in hosts or parts.fragment
            or not parts.path.startswith('/') or '\\' in value
            or any(ord(c) <= 32 or ord(c) == 127 for c in value)):
        raise ImageError('图片地址不属于该绘图服务')
    return _request(value, MAX_BYTES)


def _sniff_image(raw):
    """Return 'png'/'jpg'/'webp' from magic bytes, or None."""
    if raw.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png'
    if raw.startswith(b'\xff\xd8'):
        return 'jpg'
    if raw.startswith(b'RIFF') and raw[8:12] == b'WEBP':
        return 'webp'
    return None


def _normalized_base64(value, limit, label):
    """Normalize provider/client base64 before strict decoding.

    Providers sometimes wrap the payload every 76 characters, prepend a
    ``data:image/...;base64,`` header, or omit the trailing ``=`` padding.
    ``base64.b64decode(..., validate=True)`` rejects all of those, so fold
    whitespace and restore padding first, then bound the clean payload.
    """
    if not isinstance(value, str):
        raise ImageError('%s数据无效' % label)
    text = value.strip()
    if text[:5].lower() == 'data:':
        _, sep, text = text.partition(',')
        if not sep:
            raise ImageError('%s数据无效' % label)
        text = text.strip()
    digits = ''.join(text.split())
    if not digits:
        raise ImageError('%s数据为空' % label)
    if len(digits) > limit:
        raise ImageError('%s数据太大' % label)
    return digits + '=' * (-len(digits) % 4)


def _decode_b64_image(encoded):
    """Decode the b64_json body of an image response, tolerating whitespace."""
    digits = _normalized_base64(encoded, 4 * ((MAX_BYTES + 2) // 3),
                                '绘图服务返回的图片')
    try:
        return base64.b64decode(digits, validate=True)
    except (binascii.Error, ValueError):
        raise ImageError('绘图服务返回的图片数据无效') from None


def _reference_data_url(value):
    """Validate one reference and return its canonical URL and decoded byte count.

    The client contract is a ``data:image/png;base64,...`` string of at most
    10 MB decoded. Arbitrary URLs and non-whitelisted MIME types are rejected
    here, and the magic bytes must match the declared type.
    """
    if not isinstance(value, str) or not value.strip():
        raise ImageError('参考图片必须是图片 data URL')
    text = value.strip()
    if text[:5].lower() != 'data:':
        raise ImageError('参考图片必须是图片 data URL')
    head, sep, body = text.partition(',')
    if not sep:
        raise ImageError('参考图片数据无效')
    header = head[5:].strip().lower()
    if not header.endswith(';base64'):
        raise ImageError('参考图片必须是 base64 data URL')
    mime = header[:-len(';base64')].strip()
    if mime == 'image/jpg':
        mime = 'image/jpeg'
    if mime not in REFERENCE_MIMES:
        raise ImageError('参考图片仅支持 PNG、JPEG 或 WebP')
    digits = _normalized_base64(body, MAX_REFERENCE_CHARS, '参考图片')
    try:
        raw = base64.b64decode(digits, validate=True)
    except (binascii.Error, ValueError):
        raise ImageError('参考图片数据无效') from None
    if not 0 < len(raw) <= MAX_REFERENCE_BYTES:
        raise ImageError('参考图片为空或超过 10 MB')
    if _sniff_image(raw) != REFERENCE_MIMES[mime]:
        raise ImageError('参考图片内容与声明的格式不符')
    # Re-encode so the provider receives canonical base64, never the raw input.
    return 'data:%s;base64,%s' % (mime, base64.b64encode(raw).decode('ascii')), len(raw)


def _references(data):
    if 'images' in data:
        if 'image' in data:
            raise ImageError('请仅使用一个参考图字段')
        values = data['images']
        if not isinstance(values, list):
            raise ImageError('参考图片必须是列表')
        if len(values) > MAX_REFERENCES:
            raise ImageError('参考图片最多 3 张')
    else:
        values = [] if data.get('image') is None else [data['image']]

    urls = []
    total = 0
    for value in values:
        url, size = _reference_data_url(value)
        total += size
        if total > MAX_TOTAL_REFERENCE_BYTES:
            raise ImageError('参考图片总大小超过 20 MiB')
        urls.append(url)
    return urls


def _reference_digest(urls):
    if not urls:
        return None
    digest = hashlib.sha256()
    for index, url in enumerate(urls):
        # Canonical URLs cannot contain NUL. A single URL keeps its legacy hash.
        if index:
            digest.update(b'\x00')
        digest.update(url.encode('ascii'))
    return digest.hexdigest()


def _upstream_category(answer):
    """Map an upstream error body to a fixed, safe category.

    The body itself is never surfaced (it may embed secrets, paths, base64
    or user content); only the constant labels below can reach the room.
    """
    if not isinstance(answer, dict):
        return ''
    error = answer.get('error')
    if isinstance(error, dict):
        text = ' '.join(str(error.get('message') or '').split())
        code = str(error.get('code') or error.get('type') or '')
    elif isinstance(error, str):
        text, code = ' '.join(error.split()), ''
    else:
        text = ' '.join(str(answer.get('message') or '').split())
        code = str(answer.get('code') or '')
    probe = ('%s %s' % (code, text)).lower()
    for needle, label in _SAFE_ERRORS:
        if needle in probe:
            return label
    return ''


def _missing_image(answer):
    category = _upstream_category(answer)
    if category:
        raise ImageError('绘图服务未返回图片（%s）' % category)
    raise ImageError('绘图服务未返回图片')


def _gpt_image(answer, endpoint):
    data = answer.get('data') if isinstance(answer, dict) else None
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        _missing_image(answer)
    item = data[0]
    # b64_json wins even when the response also carries revised_prompt or
    # other metadata; extra keys must not affect parsing.
    if 'b64_json' in item:
        return _decode_b64_image(item['b64_json'])
    if isinstance(item.get('url'), str):
        return _result_url(item['url'], {urlsplit(endpoint).hostname})
    _missing_image(answer)


def _qwen_image(answer):
    content = None
    if isinstance(answer, dict):
        try:
            content = answer['output']['choices'][0]['message']['content']
        except (KeyError, IndexError, TypeError):
            content = None
    if not isinstance(content, list):
        _missing_image(answer)
    image = next((part['image'] for part in content
                  if isinstance(part, dict) and part.get('image')), None)
    if not isinstance(image, str) or not image:
        _missing_image(answer)
    return _result_url(image, QWEN_RESULT_HOSTS)


def _image_extension(raw):
    # Bound browser decode dimensions as well as the compressed file size.
    if not 0 < len(raw) <= MAX_BYTES:
        raise ImageError('图片为空或超过 8 MB')
    if (raw.startswith(b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR') and len(raw) >= 45
            and raw.endswith(b'\x00\x00\x00\x00IEND\xaeB`\x82')):
        width, height = struct.unpack('>II', raw[16:24])
        ext = 'png'
    elif raw.startswith(b'\xff\xd8') and raw.endswith(b'\xff\xd9'):
        i = 2
        while i + 9 < len(raw) and raw[i] == 255:
            marker = raw[i + 1]
            if marker in (0xc0, 0xc1, 0xc2):
                height, width = struct.unpack('>HH', raw[i+5:i+9])
                break
            size = int.from_bytes(raw[i+2:i+4], 'big')
            if size < 2 or marker == 0xda:
                raise ImageError('JPEG 图片格式无效')
            i += size + 2
        else:
            raise ImageError('JPEG 图片格式无效')
        ext = 'jpg'
    else:
        raise ImageError('绘图服务未返回有效的 PNG 或 JPEG 图片')
    if not (1 <= width <= 8192 and 1 <= height <= 8192 and width * height <= 16777216):
        raise ImageError('图片尺寸无效或太大')
    return ext


def _json_answer(body):
    try:
        return json.loads(body)
    except (UnicodeError, ValueError):
        raise ImageError('绘图服务返回的数据格式无效') from None


def _openai_edit(model, prompt, references):
    boundary = uuid.uuid4().hex
    parts = []
    for name, value in [('model', model), ('prompt', prompt), ('n', '1')]:
        parts.append(('Content-Disposition: form-data; name="%s"\r\n\r\n%s' % (name, value)).encode())
    for index, ref in enumerate(references):
        header, encoded = ref.split(',', 1)
        mime = header[5:].split(';')[0]
        parts.append(('Content-Disposition: form-data; name="image[]"; filename="ref%d.%s"\r\n'
                      'Content-Type: %s\r\n\r\n' % (index, REFERENCE_MIMES[mime], mime)).encode()
                     + base64.b64decode(encoded))
    marker = ('--' + boundary).encode()
    body = b''.join(marker + b'\r\n' + part + b'\r\n' for part in parts) + marker + b'--\r\n'
    return 'multipart/form-data; boundary=' + boundary, body


def generate(mid, prompt, key, uploads, references=()):
    endpoint, _, model = ROUTES[mid]
    if mid in ('openai', 'gpt'):
        payload = {'model': model, 'prompt': prompt, 'n': 1}
        if references and mid == 'openai':
            endpoint = 'https://api.openai.com/v1/images/edits'
            payload = _openai_edit(model, prompt, references)
        elif references:
            endpoint = GPT_EDIT_URL
            payload['images'] = [{'image_url': url} for url in references]
    else:
        content = [{'image': url} for url in references]
        content.append({'text': prompt})
        endpoint = QWEN_URL
        payload = {'model': model,
                   'input': {'messages': [{'role': 'user', 'content': content}]},
                   'parameters': {'n': 1}}
    answer = _json_answer(_request(endpoint, MAX_JSON, payload, key))
    raw = _qwen_image(answer) if mid == 'qwen' else _gpt_image(answer, endpoint)
    ext = _image_extension(raw)
    os.makedirs(uploads, exist_ok=True)
    name = uuid.uuid4().hex + '.' + ext
    path = os.path.join(uploads, name)
    file = open(path, 'xb')
    try:
        with file:
            file.write(raw)
    except OSError:
        os.remove(path)
        raise
    return '/uploads/' + name


class ImageJobs:
    def __init__(self):
        self.lock = threading.RLock()
        self.active = set()

    def running(self, room_name):
        with self.lock:
            return room_name in self.active

    def start(self, data, members, get_room, uploads, spawn):
        if (not isinstance(data, dict)
                or not {'room', 'prompt', 'request_id'} <= set(data) <=
                {'room', 'prompt', 'request_id', 'image', 'images'}):
            raise ImageError('绘图请求字段无效')
        room_name, prompt, rid = data['room'], data['prompt'], data['request_id']
        if not isinstance(room_name, str) or not room_name.startswith('dm-'):
            raise ImageError('仅支持 GPT 与千问私聊绘图', 403)
        mid = room_name[3:]
        member = next((m for m in members if m['id'] == mid), None)
        if member is None:
            raise ImageError('成员未配置', 404)
        route = selected_route(member)
        if not route:
            raise ImageError('请先在成员设置中导入绘图模型', 403)
        if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 2000:
            raise ImageError('绘图描述应为 1 到 2000 个字符')
        prompt = prompt.strip()
        prompt.encode('utf-8')  # Reject isolated UTF-16 surrogates before persisting.
        try:
            uid = uuid.UUID(rid) if isinstance(rid, str) else None
        except ValueError:
            uid = None
        if uid is None or uid.version != 4 or str(uid) != rid:
            raise ImageError('请求标识无效')
        references = _references(data)
        ref_sha256 = _reference_digest(references)
        with self.lock:
            room = get_room(room_name)
            for msg in room.all():
                if msg.get('role') == 'human' and msg.get('request_id') == rid:
                    if (msg.get('text') != prompt
                            or msg.get('ref_sha256') != ref_sha256):
                        raise ImageError('请求标识已用于其他描述', 409)
                    return
            if room_name in self.active:
                raise ImageError('本私聊正在绘图，请等待完成', 409)
            _, label, model = ROUTES[route]
            key = drawing_key(label)
            if not key:
                raise ImageError('请在密钥管理中配置 %s' % label)
            entry = {'role': 'human', 'kind': 'image', 'member': '主人', 'text': prompt,
                     'request_id': rid, 'tokens': 0}
            if references:
                entry.update(ref=True, ref_count=len(references), ref_sha256=ref_sha256)
            room.append(entry)
            self.active.add(room_name)
            result = {'role': 'member', 'kind': 'image', 'member': member['name'],
                      'model': model, 'request_id': rid, 'tokens': 0}
            if references:
                result.update(ref=True, ref_count=len(references))
            try:
                spawn(self._run, room, route, prompt, key, uploads, result, references)
            except Exception:
                self.active.discard(room_name)
                room.append(dict(result, ok=False, text='绘图任务未能启动'))
                raise ImageError('绘图任务未能启动', 503)

    def _run(self, room, mid, prompt, key, uploads, result, references=()):
        try:
            try:
                url = generate(mid, prompt, key, uploads, references)
                result.update(ok=True, text='已生成图片', images=[url])
            except ImageError as exc:
                result.update(ok=False, text=str(exc))
            except Exception:
                # Never persist upstream bodies, signed URLs, or exception strings.
                result.update(ok=False, text='绘图未完成，请检查服务连接和图片响应')
            room.append(result)
        finally:
            with self.lock:
                self.active.discard(room.name)
