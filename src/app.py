# -*- coding: utf-8 -*-
"""app：启动入口。起本地服务 + 打开浏览器。双击/命令行均可。"""
import threading
import webbrowser

import server

PORT = 8760


def main():
    threading.Timer(0.8, lambda: webbrowser.open(
        'http://127.0.0.1:%d/' % PORT)).start()
    server.serve(PORT)


if __name__ == '__main__':
    main()
