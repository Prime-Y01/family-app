# -*- coding: utf-8 -*-
"""临时探测：claude 重试 + gemini-3.8-flash 成本对比"""
import adapters, config

members = {m['id']: m for m in config.load_members()}

claude = members['claude']
print('[大小姐重试]', adapters.ping(claude))

gem = dict(members['gemini'])
gem['model'] = 'gemini-3.8-flash'
print('[哈吉米·flash 版]', adapters.ping(gem))
