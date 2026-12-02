# -*- coding: utf-8 -*-
"""desktop：把「家庭」装进独立窗口（pywebview / WebView2）。

双击 D:\\DSH\\family\\启动家庭.bat 走这里：
  · 后台线程起本地服务（8760）
  · 主线程开一个原生窗口，标题「家庭」，无地址栏
  · 关窗口即退出服务
如果 pywebview 没装好，自动退回浏览器模式。
"""
import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

PORT = 8760
URL = 'http://127.0.0.1:%d/' % PORT


def _serve():
    import server
    server.serve(PORT)


def main():
    threading.Thread(target=_serve, daemon=True).start()

    # 等服务就绪
    import socket
    for _ in range(50):
        try:
            with socket.create_connection(('127.0.0.1', PORT), timeout=0.5):
                break
        except OSError:
            time.sleep(0.2)

    try:
        import webview
    except ImportError:
        import webbrowser
        print('没装 pywebview，用浏览器打开：', URL)
        webbrowser.open(URL)
        time.sleep(3600)
        return

    window = webview.create_window(
        '家庭 · Family', URL,
        width=1280, height=860, min_size=(900, 600),
        background_color='#0e1116',
    )
    webview.start(debug=False)
    # 窗口关闭后进程退出
    os._exit(0)


if __name__ == '__main__':
    main()
