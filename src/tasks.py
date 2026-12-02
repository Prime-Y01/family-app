# -*- coding: utf-8 -*-
"""tasks：共享任务板。

成员通过工具认领任务；任务可以声明要动的文件，
认领时如果和别的"进行中"任务撞了文件，会给出警告（不阻塞）。
数据落盘 data/tasks.json，人类和模型都能看。
"""
import json
import os
import threading
import time

import config

DEFAULT = {'next_id': 1, 'tasks': []}


def _now():
    return time.strftime('%Y-%m-%d %H:%M')


class TaskBoard:
    def __init__(self):
        self.path = os.path.join(config.DATA_DIR, 'tasks.json')
        self.lock = threading.RLock()
        config.ensure_dirs()
        if not os.path.exists(self.path):
            self._write(DEFAULT)

    # ---------- 存取 ----------
    def _read(self):
        try:
            with open(self.path, encoding='utf-8') as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return dict(DEFAULT)
            data.setdefault('next_id', 1)
            data.setdefault('tasks', [])
            return data
        except (OSError, ValueError):
            return dict(DEFAULT)

    def _write(self, data):
        tmp = self.path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    # ---------- 查询 ----------
    def all(self):
        with self.lock:
            return self._read()['tasks']

    def open_count(self):
        return sum(1 for t in self.all() if t.get('status') != 'done')

    def brief(self):
        tasks = [t for t in self.all() if t.get('status') != 'done']
        if not tasks:
            return ''
        doing = [t for t in tasks if t.get('status') == 'doing']
        line = '\n【共享任务板】%d 个未完成' % len(tasks)
        if doing:
            line += '，进行中：' + '、'.join(
                '%s(%s)' % (t.get('title', '')[:12], t.get('owner', ''))
                for t in doing[:5])
        line += '。需要时用 task_list 查看细节，动手前先 task_claim 认领。\n'
        return line

    def _find(self, tasks, task_id):
        for t in tasks:
            if str(t.get('id')) == str(task_id):
                return t
        return None

    # ---------- 给模块用的操作 ----------
    def add(self, title, detail='', files=None, owner=''):
        with self.lock:
            data = self._read()
            tid = data['next_id']
            data['next_id'] = tid + 1
            data['tasks'].append({
                'id': tid,
                'title': (title or '').strip()[:80] or ('任务%d' % tid),
                'detail': (detail or '').strip()[:800],
                'files': [f.strip() for f in (files or []) if f.strip()][:10],
                'owner': owner,
                'status': 'doing' if owner else 'todo',
                'created': _now(),
                'updated': _now(),
            })
            self._write(data)
            return tid

    def claim(self, task_id, owner):
        with self.lock:
            data = self._read()
            t = self._find(data['tasks'], task_id)
            if not t:
                return '没有这个任务：%s' % task_id
            if t.get('status') == 'done':
                return '任务 %s 已经完成了' % task_id
            if t.get('owner') and t['owner'] != owner:
                return '任务 %s 已被 %s 认领，先别抢' % (task_id, t['owner'])
            # 文件冲突检查
            conflicts = []
            mine = set(t.get('files') or [])
            if mine:
                for other in data['tasks']:
                    if other is t or other.get('status') != 'doing':
                        continue
                    shared = mine & set(other.get('files') or [])
                    if shared:
                        conflicts.append('%s（%s）在动 %s' % (
                            other.get('title', '')[:16],
                            other.get('owner', '?'),
                            '、'.join(sorted(shared))))
            t['owner'] = owner
            t['status'] = 'doing'
            t['updated'] = _now()
            self._write(data)
        msg = '已认领任务 %s：%s' % (task_id, t['title'])
        if conflicts:
            msg += '\n⚠ 文件可能撞车：' + '；'.join(conflicts) + \
                   '\n建议先沟通，或写入前用 apply_patch 并检查版本。'
        return msg

    def complete(self, task_id, owner, force=False):
        with self.lock:
            data = self._read()
            t = self._find(data['tasks'], task_id)
            if not t:
                return '没有这个任务：%s' % task_id
            if t.get('owner') and t['owner'] != owner and not force:
                return '任务 %s 归 %s，只有本人或主人能标记完成' % (
                    task_id, t['owner'])
            t['status'] = 'done'
            t['owner'] = t.get('owner') or owner
            t['updated'] = _now()
            self._write(data)
            return '任务 %s 已完成：%s' % (task_id, t['title'])

    def release(self, task_id, owner):
        with self.lock:
            data = self._read()
            t = self._find(data['tasks'], task_id)
            if not t:
                return '没有这个任务：%s' % task_id
            if t.get('owner') and t['owner'] != owner:
                return '任务 %s 归 %s，不能替别人释放' % (task_id, t['owner'])
            t['owner'] = ''
            t['status'] = 'todo'
            t['updated'] = _now()
            self._write(data)
            return '已放开任务 %s，回到待认领' % task_id

    def remove(self, task_id):
        with self.lock:
            data = self._read()
            before = len(data['tasks'])
            data['tasks'] = [t for t in data['tasks']
                             if str(t.get('id')) != str(task_id)]
            self._write(data)
            return before - len(data['tasks'])

    # ---------- 工具入口 ----------
    def handle(self, member_name, name, args):
        if name == 'task_list':
            tasks = [t for t in self.all() if t.get('status') != 'done']
            if not tasks:
                return '任务板是空的。可以用 task_add 建一个。'
            rows = []
            for t in tasks:
                rows.append('[%s] %s · %s · 归 %s%s' % (
                    t['id'], t['title'],
                    '进行中' if t['status'] == 'doing' else '待认领',
                    t.get('owner') or '无人',
                    (' · 文件：' + '、'.join(t['files'])) if t.get('files') else ''))
            return '未完成任务：\n' + '\n'.join(rows)

        if name == 'task_add':
            files = args.get('files') or ''
            if isinstance(files, str):
                files = [x.strip() for x in files.replace(';', ',').split(',')]
            tid = self.add(args.get('title', ''), args.get('detail', ''),
                           files, owner=member_name)
            return '已创建任务 %s（你自己是负责人）：%s' % (tid, args.get('title', ''))

        if name == 'task_claim':
            return self.claim(args.get('id', ''), member_name)
        if name == 'task_complete':
            return self.complete(args.get('id', ''), member_name)
        if name == 'task_release':
            return self.release(args.get('id', ''), member_name)
        return '没有这个任务工具：%s' % name
