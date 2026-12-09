# -*- coding: utf-8 -*-
"""Independent, bounded reviews of a shared brief."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
import threading
import time

import adapters

MIN_REVIEWERS = 2
MAX_REVIEWERS = 6
MAX_BRIEF = 6000
MAX_OUTPUT = 1000
MAX_PARALLEL = 3
TIMEOUT = 45
MAX_REQUEST_BYTES = 48 * 1024

PROMPT = (
    '独立评审用户给出的同一份简报，只依据简报和你已有的知识，用简报的语言作答。'
    '给出简短结论、最值得重视的问题及其理由，以及可执行的改进建议。'
    '区分事实、假设和待核实事项。不要虚构证据，不要要求或调用外部工具。'
)


class ReviewError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class ReviewDesk:
    def __init__(self):
        self._lock = threading.Lock()
        self._latest = None
        self._number = 0

    def state(self):
        with self._lock:
            return deepcopy(self._latest)

    def start(self, data, members, public):
        if not isinstance(data, dict):
            raise ReviewError('请求格式无效')
        brief = data.get('brief')
        if not isinstance(brief, str) or not brief.strip():
            raise ReviewError('请填写需要评审的简报')
        if len(brief) > MAX_BRIEF:
            raise ReviewError('简报最多 %s 字符' % MAX_BRIEF)
        try:
            brief.encode('utf-8')
        except UnicodeEncodeError:
            raise ReviewError('简报包含无效字符') from None
        selected = data.get('reviewers')
        if not isinstance(selected, list) or not MIN_REVIEWERS <= len(selected) <= MAX_REVIEWERS:
            raise ReviewError('请选择 %s–%s 个模型' % (MIN_REVIEWERS, MAX_REVIEWERS))
        by_id = {m['id']: m for m in members}
        targets, identities = [], set()
        for item in selected:
            if not isinstance(item, dict) or not isinstance(item.get('id'), str):
                raise ReviewError('模型选择无效')
            member = by_id.get(item['id'])
            if not member or member['model'] != item.get('model'):
                raise ReviewError('成员配置已变更，请重新选择模型', 409)
            identity = (member['base_url'].rstrip('/'), member['model'])
            if identity in identities:
                raise ReviewError('同一通道的同一模型只能选择一次')
            identities.add(identity)
            targets.append(dict(member))
        roster = [{**public(m), 'status': 'queued'} for m in targets]
        if not all(m['ready'] for m in roster):
            raise ReviewError('所选成员中有通道未配置 API Key')
        for row in roster:
            del row['ready']
        with self._lock:
            if self._latest and self._latest['running']:
                raise ReviewError('已有评审正在进行，请等待本轮结束', 409)
            previous = self._latest
            self._number += 1
            self._latest = {'id': self._number, 'brief': brief, 'running': True, 'results': roster}
            try:
                threading.Thread(target=self._run, args=(targets, brief), daemon=True).start()
            except RuntimeError:
                self._latest = previous
                raise ReviewError('无法启动评审，请稍后再试', 503) from None
            return deepcopy(self._latest)

    def _update(self, index, **fields):
        with self._lock:
            self._latest['results'][index].update(fields)

    def _run(self, targets, brief):
        def work(index, member):
            self._update(index, status='running')
            started = time.monotonic()
            reply = adapters.review_once(member, PROMPT, brief, MAX_OUTPUT, TIMEOUT)
            self._update(index, status='error' if 'error' in reply else 'done',
                         elapsed=round(time.monotonic() - started, 1), **reply)

        try:
            with ThreadPoolExecutor(max_workers=MAX_PARALLEL) as pool:
                futures = {pool.submit(work, i, m): i for i, m in enumerate(targets)}
                for future in as_completed(futures):
                    try:
                        future.result()
                    except Exception:
                        self._update(futures[future], status='error', error='评审未完成')
        finally:
            with self._lock:
                for row in self._latest['results']:
                    if row['status'] in ('queued', 'running'):
                        row.update(status='error', error='评审未完成')
                self._latest['running'] = False
