# -*- coding: utf-8 -*-
"""本地开发入口：python run.py （容器内由 gunicorn 启动）。"""
from app import create_app

app = create_app()

if __name__ == "__main__":
    # threaded=True：状态机内部自带锁，开发服务器多线程也安全
    app.run(host="0.0.0.0", port=8000, threaded=True)
