import base64
from email.message import Message
import hashlib
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import uuid
from unittest.mock import Mock, patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import images

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j6iMAAAAASUVORK5CYII=')
PNG_B64 = base64.b64encode(PNG).decode('ascii')
PNG_DATA_URL = 'data:image/png;base64,' + PNG_B64
JPEG_DATA_URL = 'data:image/jpeg;base64,' + base64.b64encode(b'\xff\xd8\xff\xd9').decode()
WEBP_DATA_URL = 'data:image/webp;base64,' + base64.b64encode(b'RIFF\x04\x00\x00\x00WEBP').decode()


def make_large_png(data_bytes=1400 * 1024):
    """A structurally valid PNG just over 1.4 MB (large b64 = ~1.9 MB)."""
    data = b'\x00' * data_bytes
    chunk = (struct.pack('>I', len(data)) + b'caBX' + data
             + struct.pack('>I', zlib.crc32(b'caBX' + data) & 0xffffffff))
    return PNG[:33] + chunk + PNG[33:]


def image_request(mid, prompt='画一座山', **extra):
    return dict(room='dm-' + mid, prompt=prompt, request_id=str(uuid.uuid4()), **extra)


def configured_member(mid):
    member = dict(id=mid, name='member')
    member['image_model'] = next(c for c in images.image_choices(member) if c['endpoint'] == images.ROUTES[mid][0])
    return member


def run_job(mid, data, responses, directory):
    """Run ImageJobs.start synchronously with mocked credential and upstream."""
    room = Mock(name='room')
    room.name = 'dm-' + mid
    history = []
    room.all.side_effect = lambda: list(history)
    room.append.side_effect = history.append
    with patch.object(images.config, 'load_credential', return_value='fake'), \
            patch.object(images, '_request', side_effect=list(responses)) as upstream:
        jobs = images.ImageJobs()
        jobs.start(data, [configured_member(mid)], lambda _: room, directory,
                   lambda fn, *args: fn(*args))
    return history, upstream


class ImageRoutingTests(unittest.TestCase):
    def test_each_member_uses_its_own_model_and_key_once(self):
        for mid,label in [('gpt','GPT Image'),('qwen','ALIYUN_QWEN_API_KEY')]:
            with self.subTest(mid=mid), tempfile.TemporaryDirectory() as directory:
                room = Mock(name='room'); room.name='dm-'+mid; history=[]
                room.all.side_effect=lambda:list(history); room.append.side_effect=history.append
                req=dict(room=room.name,prompt='画一座山',request_id=str(uuid.uuid4()))
                result_url='https://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/example.png'
                result={'data':[{'b64_json':PNG_B64}]} if mid=='gpt' else {'output':{'choices':[{'message':{'content':[{'image':result_url}]}}]}}
                with patch.object(images.config,'load_credential',return_value='fake') as credential, patch.object(images,'_request',side_effect=[json.dumps(result).encode(),PNG]) as upstream:
                    jobs=images.ImageJobs(); args=(req,[configured_member(mid)],lambda _:room,directory,lambda fn,*a:fn(*a))
                    jobs.start(*args);jobs.start(*args)
                    credential.assert_called_once_with(label)
                    url,limit,payload,key=upstream.call_args_list[0].args
                    self.assertEqual(url,images.ROUTES[mid][0]);self.assertEqual(payload['model'],images.ROUTES[mid][2]);self.assertEqual(key,'fake')
                    self.assertEqual(upstream.call_count,1 if mid=='gpt' else 2)
                    if mid=='qwen':self.assertEqual(upstream.call_args_list[1].args,(result_url,images.MAX_BYTES))
                self.assertEqual(len(history),2);self.assertTrue(history[-1]['ok']);self.assertEqual((Path(directory)/Path(history[-1]['images'][0]).name).read_bytes(),PNG)

    def test_public_roster_and_runtime_ids_offer_only_matching_models(self):
        roster_path = Path(__file__).resolve().parents[1] / 'config' / 'roster.sample.json'
        roster = json.loads(roster_path.read_text(encoding='utf-8'))['members']
        offered = {m['id']: [c['key_env'] for c in images.image_choices(m)] for m in roster}
        self.assertEqual(offered.pop('gpt'), ['OPENAI_API_KEY', 'GPT Image'])
        self.assertEqual(offered.pop('qwen'), ['ALIYUN_QWEN_API_KEY'])
        self.assertFalse(any(offered.values()))
        self.assertTrue(all(images.selected_route(m) is None for m in roster))
        for mid, provider, expected in [('assistant-2', 'openai', 'gpt'), ('ali01', 'aliyun-qwen', 'qwen'),
                                        ('gpt', 'enderroses', 'gpt'), ('claude', 'openai', None),
                                        ('gpt', 'qwen', None), ('qwen', 'openai', None)]:
            self.assertEqual(images.member_family(dict(id=mid, provider=provider)), expected)

    def test_image_settings_and_generation_require_explicit_valid_import(self):
        import server
        from contextlib import ExitStack
        app = object.__new__(server.Handler)
        member = dict(id='assistant-2', provider='openai', name='Assistant', model='chat')
        choice = images.image_choices(member)[0]
        room = Mock()
        room.all.return_value = []
        req = image_request(member['id'])
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            for attr, value in [('CONFIG_DIR', tmp), ('MEMBERS_JSON', str(Path(tmp) / 'members.json'))]:
                stack.enter_context(patch.object(images.config, attr, value))
            images.config.save_members([member], {})
            stack.enter_context(patch.object(server, 'MEMBERS', [member]))
            stack.enter_context(patch.object(server, 'reload_members', side_effect=lambda: setattr(server, 'MEMBERS', images.config.load_members())))
            stack.enter_context(patch.object(server, 'get_room', return_value=room))
            credential = stack.enter_context(patch.object(images.config, 'load_credential', return_value='fake'))
            upstream = stack.enter_context(patch.object(images, '_request', return_value=json.dumps({'data': [{'b64_json': PNG_B64}]}).encode()))
            def configure(value):
                app._configure_image({'id': member['id'], 'image_model': value})
            def start():
                images.ImageJobs().start(req, server.MEMBERS, lambda _: room, tmp, lambda f, *a: f(*a))
            def assert_blocked():
                self.assertIsNone(app._state(req['room'])['image_model'])
                with self.assertRaises(images.ImageError):
                    start()
            assert_blocked()
            for bad in [dict(choice, endpoint='https://example.org'), dict(choice, model='chat'),
                        dict(choice, key_env='ALIYUN_QWEN_API_KEY'), configured_member('qwen')['image_model']]:
                with self.assertRaises(images.ImageError):
                    configure(bad)
            credential.return_value = '  '
            with self.assertRaises(images.ImageError):
                configure(choice)
            credential.return_value = 'fake'
            configure(choice)
            self.assertEqual(app._state(req['room'])['image_model'], choice)
            self.assertEqual(images.config.load_members()[0]['image_model'], choice)
            credential.return_value = None
            assert_blocked()
            upstream.assert_not_called()
            credential.return_value = 'fake'
            start()
            self.assertEqual(upstream.call_args.args[0], choice['endpoint'])
            credential.assert_called_with('OPENAI_API_KEY')
            configure(None)
            assert_blocked()
            self.assertNotIn('image_model', images.config.load_members()[0])
            upstream.assert_called_once()

    def test_official_openai_edit_routes_multipart_only_to_openai(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(images, '_request', return_value=json.dumps({'data': [{'b64_json': PNG_B64}]}).encode()) as upstream:
            images.generate('openai', 'draw', 'fake', tmp, [PNG_DATA_URL, WEBP_DATA_URL])
        url, _, (mime, body), _ = upstream.call_args.args
        self.assertEqual(url, 'https://api.openai.com/v1/images/edits')
        self.assertTrue(mime.startswith('multipart/form-data; boundary='))
        self.assertEqual(body.count(b'name="image[]"'), 2)
        self.assertIn(PNG, body)

    def test_other_members_and_group_cannot_generate(self):
        for room in ['living','dm-claude','dm-grok','dm-gemini','dm-deepseek']:
            with self.subTest(room=room),self.assertRaises(images.ImageError):
                images.ImageJobs().start(dict(room=room,prompt='x',request_id=str(uuid.uuid4())),[],None,None,None)

    def test_no_fallback_when_provider_fails(self):
        job=images.ImageJobs(); room=Mock();room.name='dm-gpt'
        with patch.object(images,'_request',side_effect=images.ImageError('HTTP 403')) as upstream:
            job._run(room,'gpt','x','fake','unused',{})
        self.assertEqual(upstream.call_count,1);self.assertFalse(room.append.call_args.args[0]['ok']);self.assertFalse(job.running(room.name))

    # ---- regression: live GPT failure: large b64 + revised_prompt + extras ----

    def test_large_wrapped_b64_with_revised_prompt_and_extra_keys(self):
        raw = make_large_png()
        encoded = base64.b64encode(raw).decode('ascii')
        self.assertGreater(len(encoded), 1024 * 1024)   # the live payload was ~1.4 MB
        wrapped = '\n'.join(encoded[i:i + 76] for i in range(0, len(encoded), 76)) + '\n'
        answer = {
            'created': 1,
            'data': [{'b64_json': wrapped,
                      'revised_prompt': 'A synthetic cat, C2PA signed',
                      'c2pa': {'manifest': True},
                      'unknown_extra': ['ignored', {'nested': 1}]}],
            'usage': {'total_tokens': 11},
        }
        with tempfile.TemporaryDirectory() as directory:
            body = json.dumps(answer).encode()
            self.assertLess(len(body), images.MAX_JSON)   # 8 MB cap still fits
            history, upstream = run_job('gpt', image_request('gpt'), [body], directory)
            result = history[-1]
            self.assertTrue(result['ok'], result['text'])
            self.assertEqual(result['text'], '已生成图片')
            self.assertEqual((Path(directory) / Path(result['images'][0]).name).read_bytes(), raw)
            url, limit, payload, key = upstream.call_args.args
            self.assertEqual(url, images.GPT_URL)
            self.assertEqual(limit, images.MAX_JSON)
            self.assertEqual(payload['model'], images.ROUTES['gpt'][2])

    def test_b64_data_url_prefix_and_missing_padding_also_decode(self):
        raw = make_large_png()
        encoded = base64.b64encode(raw).decode('ascii')
        for name, value in [('data-url', 'data:image/png;base64,' + encoded),
                            ('unpadded', encoded.rstrip('=')),
                            ('crlf-wrapped', '\r\n'.join(encoded[i:i + 64] for i in range(0, len(encoded), 64)))]:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                answer = {'data': [{'b64_json': value, 'revised_prompt': 'x'}]}
                with patch.object(images, '_request', return_value=json.dumps(answer).encode()):
                    url = images.generate('gpt', '画猫', 'fake', directory)
                self.assertEqual((Path(directory) / Path(url).name).read_bytes(), raw)

    # ---- specific parse errors instead of the generic "绘图未完成" ----

    def test_parse_failures_are_reported_specifically(self):
        cases = [
            ({'data': [{'b64_json': '!!not-base64!!'}]},
             '绘图服务返回的图片数据无效'),
            ({'data': [{'b64_json': ''}]},
             '绘图服务返回的图片数据为空'),
            ({'data': []},
             '绘图服务未返回图片'),
            ({'error': {'message': 'flagged by moderation https://signed.example/secret'}},
             '绘图服务未返回图片（内容审核未通过）'),
            ({'error': {'code': 'Throttling', 'message': 'slow down'}},
             '绘图服务未返回图片（上游限流）'),
            ({'error': {'message': 'C:\\Users\\me\\secret.txt aGVsbG8gd29ybGQ='}},
             '绘图服务未返回图片'),
        ]
        for answer, expected in cases:
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as directory:
                history, _ = run_job('gpt', image_request('gpt'),
                                     [json.dumps(answer).encode()], directory)
                self.assertFalse(history[-1]['ok'])
                self.assertEqual(history[-1]['text'], expected)
                self.assertNotIn('绘图未完成', history[-1]['text'])
                for leak in ('signed.example', 'secret.txt', 'aGVsbG8', 'slow down'):
                    self.assertNotIn(leak, history[-1]['text'])

    def test_non_json_upstream_body_is_a_specific_error(self):
        with tempfile.TemporaryDirectory() as directory:
            history, _ = run_job('gpt', image_request('gpt'), [b'<html>bad gateway</html>'],
                                 directory)
        self.assertEqual(history[-1]['text'], '绘图服务返回的数据格式无效')

    # ---- reference image (image -> image) ----

    def test_gpt_reference_uses_edits_endpoint_and_persists_only_a_marker(self):
        prompt = '把它变成油画'
        answer = {'data': [{'b64_json': PNG_B64, 'revised_prompt': 'oil painting'}]}
        with tempfile.TemporaryDirectory() as directory:
            history, upstream = run_job('gpt', image_request('gpt', prompt, image=PNG_DATA_URL),
                                        [json.dumps(answer).encode()], directory)
            url, limit, payload, key = upstream.call_args.args
            self.assertEqual(url, images.GPT_EDIT_URL)
            self.assertEqual(limit, images.MAX_JSON)
            self.assertEqual(key, 'fake')
            self.assertEqual(payload, {
                'model': images.ROUTES['gpt'][2], 'prompt': prompt,
                'images': [{'image_url': PNG_DATA_URL}], 'n': 1})
            human = history[0]
            self.assertEqual(human['text'], prompt)
            self.assertTrue(human['ref'])
            self.assertEqual(human['ref_sha256'],
                             hashlib.sha256(PNG_DATA_URL.encode('ascii')).hexdigest())
            self.assertNotIn('base64', json.dumps(human, ensure_ascii=False))
            self.assertNotIn(PNG_B64, json.dumps(history, ensure_ascii=False))
            self.assertTrue(history[-1]['ok'])
            self.assertTrue(history[-1]['ref'])
            self.assertEqual((Path(directory) / Path(history[-1]['images'][0]).name).read_bytes(), PNG)

    def test_qwen_reference_sends_text_and_image_parts(self):
        prompt = '换成水彩风格'
        result_url = 'https://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/example.png'
        answer = {'output': {'choices': [{'message': {'content': [{'image': result_url}]}}]}}
        with tempfile.TemporaryDirectory() as directory:
            history, upstream = run_job('qwen', image_request('qwen', prompt, image=PNG_DATA_URL),
                                        [json.dumps(answer).encode(), PNG], directory)
            first = upstream.call_args_list[0].args
            self.assertEqual(first[0], images.QWEN_URL)
            self.assertEqual(first[1], images.MAX_JSON)
            content = first[2]['input']['messages'][0]['content']
            self.assertEqual(content, [{'image': PNG_DATA_URL}, {'text': prompt}])
            self.assertEqual(first[2]['model'], images.ROUTES['qwen'][2])
            self.assertEqual(upstream.call_args_list[1].args, (result_url, images.MAX_BYTES))
            self.assertTrue(history[0]['ref'])
            self.assertTrue(history[-1]['ok'])

    def test_no_reference_keeps_the_current_payloads(self):
        for mid, result, expected_content in [
            ('gpt', {'data': [{'b64_json': PNG_B64}]}, None),
            ('qwen', {'output': {'choices': [{'message': {'content': [
                {'image': 'https://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/e.png'}]}}]}}, None),
        ]:
            with self.subTest(mid=mid), tempfile.TemporaryDirectory() as directory:
                responses = [json.dumps(result).encode()]
                if mid == 'qwen':
                    responses.append(PNG)
                history, upstream = run_job(mid, image_request(mid), responses, directory)
                url, _, payload, _ = upstream.call_args_list[0].args
                self.assertEqual(url, images.ROUTES[mid][0])
                self.assertNotIn('image', payload)
                self.assertNotIn('images', payload)
                if mid == 'gpt':
                    self.assertEqual(payload, {'model': images.ROUTES['gpt'][2],
                                               'prompt': '画一座山', 'n': 1})
                else:
                    self.assertEqual(payload['input']['messages'][0]['content'],
                                     [{'text': '画一座山'}])
                self.assertNotIn('ref', history[0])
                self.assertTrue(history[-1]['ok'])

    def test_reference_validation_rejects_urls_and_bad_types(self):
        cases = [
            ('https://example.com/cat.png', '参考图片必须是图片 data URL'),
            ('http://127.0.0.1/cat.png', '参考图片必须是图片 data URL'),
            ('data:text/html;base64,PGgxPmhpPC9oMT4=', '参考图片仅支持 PNG、JPEG 或 WebP'),
            ('data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=', '参考图片仅支持 PNG、JPEG 或 WebP'),
            ('data:image/png;base64,', '参考图片数据为空'),
            ('data:image/png;base64,!!!!', '参考图片数据无效'),
            ('data:image/jpeg;base64,' + PNG_B64, '参考图片内容与声明的格式不符'),
            ('data:image/png;base64,' + base64.b64encode(b'not an image').decode(),
             '参考图片内容与声明的格式不符'),
        ]
        for value, expected in cases:
            with self.subTest(value=value):
                room = Mock()
                data = image_request('gpt', image=value)
                with self.assertRaises(images.ImageError) as caught:
                    images.ImageJobs().start(data, [configured_member('gpt')],
                                             lambda _: room, 'unused', lambda *_: None)
                self.assertEqual(str(caught.exception), expected)
                room.append.assert_not_called()

    def test_reference_size_and_request_caps_match_the_contract(self):
        self.assertEqual(images.MAX_REFERENCE_BYTES, 10 * 1024 * 1024)
        self.assertGreaterEqual(images.MAX_REQUEST, 4 * ((10 * 1024 * 1024 + 2) // 3))
        with patch.object(images, 'MAX_REFERENCE_CHARS', 64):
            with self.assertRaises(images.ImageError) as caught:
                images._reference_data_url('data:image/png;base64,' + 'A' * 68)
        self.assertEqual(str(caught.exception), '参考图片数据太大')
        bigger = 'data:image/png;base64,' + base64.b64encode(make_large_png(40)).decode()
        with patch.object(images, 'MAX_REFERENCE_BYTES', 100):
            with self.assertRaises(images.ImageError) as caught:
                images._reference_data_url(bigger)
        self.assertEqual(str(caught.exception), '参考图片为空或超过 10 MB')

    def test_three_ordered_references_reach_each_provider_once(self):
        refs = [WEBP_DATA_URL, PNG_DATA_URL, JPEG_DATA_URL]
        result_url = 'https://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/e.png'
        qwen_response = {'output': {'choices': [{'message': {'content': [{'image': result_url}]}}]}}
        for mid in ('gpt', 'qwen'):
            with self.subTest(mid=mid), tempfile.TemporaryDirectory() as directory:
                responses = ([json.dumps({'data': [{'b64_json': PNG_B64}]}).encode()]
                             if mid == 'gpt' else [json.dumps(qwen_response).encode(), PNG])
                history, upstream = run_job(mid, image_request(mid, 'combine', images=refs),
                                            responses, directory)
                url, _, payload, _ = upstream.call_args_list[0].args
                if mid == 'gpt':
                    self.assertEqual(url, images.GPT_EDIT_URL)
                    self.assertEqual(payload['images'], [{'image_url': ref} for ref in refs])
                    self.assertEqual(upstream.call_count, 1)
                else:
                    self.assertEqual(url, images.QWEN_URL)
                    self.assertEqual(payload['input']['messages'][0]['content'],
                                     [{'image': ref} for ref in refs] + [{'text': 'combine'}])
                    self.assertEqual(upstream.call_count, 2)
                self.assertTrue(history[-1]['ok'])
                self.assertEqual([msg['ref_count'] for msg in history], [3, 3])
                self.assertEqual(len(list(Path(directory).iterdir())), 1)
                for ref in refs:
                    self.assertNotIn(ref.split(',')[1], json.dumps(history))

    def test_reject_invalid_lists_before_starting_a_job(self):
        cases = [dict(images=None), dict(images=PNG_DATA_URL), dict(images=[PNG_DATA_URL, None]),
                 dict(images=[PNG_DATA_URL, 'https://example.com/image']),
                 dict(images=[PNG_DATA_URL] * 4), dict(image=PNG_DATA_URL, images=[])]
        get_room = Mock()
        for fields in cases:
            with self.subTest(fields=fields), self.assertRaises(images.ImageError):
                images.ImageJobs().start(image_request('gpt', **fields), [configured_member('gpt')],
                                         get_room, 'unused', None)
        get_room.assert_not_called()

    def test_exact_decoded_size_limits_and_http_envelope(self):
        ten_mib = 10 * 1024 * 1024
        self.assertEqual(images.MAX_TOTAL_REFERENCE_BYTES, 2 * ten_mib)
        raw = b'\xff\xd8' + b'x' * (ten_mib - 2)
        url = 'data:image/jpeg;base64,' + base64.b64encode(raw).decode()
        data = image_request('gpt', prompt='图' * 2000, images=[url, url])
        self.assertLessEqual(len(json.dumps(data).encode()), images.MAX_REQUEST)
        self.assertEqual(images._references(data), [url, url])
        data['images'].append(PNG_DATA_URL)
        with self.assertRaisesRegex(images.ImageError, '20 MiB'):
            images._references(data)
        oversized = 'data:image/jpeg;base64,' + base64.b64encode(raw + b'x').decode()
        with self.assertRaises(images.ImageError):
            images._references({'images': [PNG_DATA_URL, oversized]})

    def test_replay_uses_canonical_order_and_historical_single_hash(self):
        room = Mock()
        history = []
        room.all.side_effect = lambda: list(history)
        room.append.side_effect = history.append
        spawn = Mock()
        jobs = images.ImageJobs()
        args = ([configured_member('gpt')], lambda _: room, 'unused', spawn)
        data = image_request('gpt')
        # Simulate history saved by the single-reference release.
        history.append(dict(role='human', text=data['prompt'], request_id=data['request_id'],
                            ref_sha256=hashlib.sha256(PNG_DATA_URL.encode()).hexdigest()))
        jobs.start(dict(data, images=[PNG_DATA_URL.rstrip('=')]), *args)
        spawn.assert_not_called()
        history.clear()
        with patch.object(images.config, 'load_credential', return_value='fake'):
            jobs.start(dict(data, images=[PNG_DATA_URL, JPEG_DATA_URL]), *args)
            jobs.start(dict(data, images=[PNG_DATA_URL.rstrip('='), JPEG_DATA_URL]), *args)
            for changed in ([JPEG_DATA_URL, PNG_DATA_URL], [PNG_DATA_URL],
                            [PNG_DATA_URL, PNG_DATA_URL], []):
                with self.subTest(changed=changed), self.assertRaises(images.ImageError) as caught:
                    jobs.start(dict(data, images=changed), *args)
                self.assertEqual(caught.exception.status, 409)
                self.assertIn('标识', str(caught.exception))
        spawn.assert_called_once()
        self.assertEqual(len(history), 1)

    def test_api_image_dispatch_and_wire_size_guard(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(images.config, 'DATA_DIR', directory), \
                patch.object(images.config, 'MEMORY_DIR', directory):
            import server

        body = image_request('gpt', images=[JPEG_DATA_URL, PNG_DATA_URL])
        raw = json.dumps(body).encode()
        handler = object.__new__(server.Handler)
        handler.path = '/api/image'
        handler.server = Mock(server_port=8080)
        handler.headers = Message()
        handler.headers['Host'] = 'localhost:8080'
        handler.headers['Origin'] = 'http://localhost:8080'
        handler.headers['Content-Type'] = 'application/json'
        handler.headers['Content-Length'] = str(len(raw))
        handler.rfile = io.BytesIO(raw)
        handler._json = Mock()
        with patch.object(server.image_jobs, 'start') as start:
            handler.do_POST()
            start.assert_called_once_with(body, server.MEMBERS, server.get_room, server.UPLOADS,
                                          server._spawn)
            handler._json.assert_called_once_with({'ok': True}, 202, cors=False)
            handler.headers.replace_header('Content-Length', str(images.MAX_REQUEST + 1))
            handler.rfile = Mock()
            handler.do_POST()
            self.assertEqual(handler._json.call_args.args[1], 413)
            handler.rfile.read.assert_not_called()
            start.assert_called_once()

    def test_empty_list_and_null_legacy_field_are_text_only(self):
        answer = json.dumps({'data': [{'b64_json': PNG_B64}]}).encode()
        for fields in (dict(images=[]), dict(image=None)):
            with self.subTest(fields=fields), tempfile.TemporaryDirectory() as directory:
                history, upstream = run_job('gpt', image_request('gpt', **fields), [answer], directory)
                url, _, payload, _ = upstream.call_args.args
                self.assertEqual(url, images.GPT_URL)
                self.assertNotIn('images', payload)
                self.assertNotIn('ref_sha256', history[0])
                self.assertTrue(history[-1]['ok'])

    def test_same_request_id_with_a_different_reference_is_rejected(self):
        room = Mock(name='room')
        room.name = 'dm-gpt'
        history = []
        room.all.side_effect = lambda: list(history)
        room.append.side_effect = history.append
        data = image_request('gpt', image=PNG_DATA_URL)
        answer = json.dumps({'data': [{'b64_json': PNG_B64}]}).encode()
        start = lambda payload: images.ImageJobs().start(
            payload, [configured_member('gpt')], lambda _: room,
            directory, lambda fn, *args: fn(*args))
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(images.config, 'load_credential', return_value='fake'), \
                patch.object(images, '_request', return_value=answer):
            start(data)
            self.assertEqual(len(history), 2)
            start(data)                     # identical replay is idempotent
            self.assertEqual(len(history), 2)
            other = dict(data, image='data:image/jpeg;base64,'
                         + base64.b64encode(b'\xff\xd8\xff\xd9').decode('ascii'))
            with self.assertRaises(images.ImageError) as caught:
                start(other)                # same UUID, different reference
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(len(history), 2)


if __name__ == '__main__':
    unittest.main()
