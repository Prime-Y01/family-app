# -*- coding: utf-8 -*-
"""room：房间记录。JSONL 追加，先落盘再显示；每条带自增 seq。"""
import json
import os
import threading
import time

import config


class Room:
    def __init__(self, name='living'):
        self.name = name
        self.path = os.path.join(config.DATA_DIR, 'rooms', name + '.jsonl')
        self.lock = threading.RLock()
        config.ensure_dirs()

    def _count(self):
        if not os.path.exists(self.path):
            return 0
        with open(self.path, encoding='utf-8') as f:
            return sum(1 for _ in f)

    def append(self, entry):
        entry.setdefault('ts', time.strftime('%Y-%m-%d %H:%M:%S'))
        with self.lock:
            entry['seq'] = self._count() + 1
            with open(self.path, 'a', encoding='utf-8') as f:
                f.write(json.dumps(entry, ensure_ascii=False) + '\n')
            return entry

    def all(self):
        out = []
        if os.path.exists(self.path):
            with open(self.path, encoding='utf-8') as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        out.append(json.loads(line))
                    except Exception:
                        pass
        return out

    def tail(self, n=16):
        return self.all()[-n:]

    def clear(self):
        with self.lock:
            if os.path.exists(self.path):
                arc = self.path + '.archived-' + time.strftime('%Y%m%d-%H%M%S')
                os.replace(self.path, arc)
                return arc
            return None


if __name__ == '__main__':
    r = Room('test')
    r.append({'role': 'human', 'member': '主人', 'text': 'hi'})
    print(r.all())
