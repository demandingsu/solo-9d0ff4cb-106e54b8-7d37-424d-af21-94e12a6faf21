# -*- coding: utf-8 -*-
"""剧场灯光交接演练 —— 应用工厂与路由。

两台控制台（A / B）各开一个标签页，共同操作一盏样例灯。
交接语义（关键规则均在本文件 + lighting.py 的状态机里实现）：

1. 当前控台灯（controller）可授权另一台接手 -> pending=另一台，同时 epoch+1。
2. 等候期间当前台仍可继续推杆调光。
3. 被授权台推送推杆动作时，服务端按到达顺序检查其本次拖动的移动区间：
   只要区间碰到服务端当前灯光亮度即触发接手；接手瞬间亮度不变。
4. 接手之后只有新控台能改亮度，旧控台的推杆动作不再生效。
5. 撤回授权或再次授权都会让 epoch+1；此前发出的推杆动作（即使晚到）
   因携带旧 epoch，会被服务端丢弃，既不能接手也不能改灯。
"""
from __future__ import annotations

from flask import Flask, jsonify, render_template, request

from .lighting import (
    CONSOLES,
    authorize,
    get_state,
    move_fader,
    reset,
    revoke,
)


def create_app() -> Flask:
    app = Flask(__name__)

    @app.get("/")
    def index():
        return render_template("index.html", consoles=CONSOLES)

    @app.get("/console/<console_id>")
    def console_page(console_id: str):
        if console_id not in CONSOLES:
            return "unknown console", 404
        return render_template("console.html", console_id=console_id)

    @app.get("/api/state")
    def api_state():
        return jsonify(get_state())

    @app.post("/api/console/<console_id>/authorize")
    def api_authorize(console_id: str):
        if console_id not in CONSOLES:
            return jsonify({"error": "unknown console"}), 404
        ok, info = authorize(console_id)
        if not ok:
            return jsonify({"error": info}), 409
        return jsonify(info)

    @app.post("/api/console/<console_id>/revoke")
    def api_revoke(console_id: str):
        if console_id not in CONSOLES:
            return jsonify({"error": "unknown console"}), 404
        ok, info = revoke(console_id)
        if not ok:
            return jsonify({"error": info}), 409
        return jsonify(info)

    @app.post("/api/console/<console_id>/fader")
    def api_fader(console_id: str):
        if console_id not in CONSOLES:
            return jsonify({"error": "unknown console"}), 404
        payload = request.get_json(silent=True) or {}
        try:
            value = float(payload.get("value"))
            epoch = int(payload.get("epoch"))
            seq = int(payload.get("seq"))
        except (TypeError, ValueError):
            return jsonify({"error": "value(float)/epoch(int)/seq(int) required"}), 400
        if not (0.0 <= value <= 100.0):
            return jsonify({"error": "value out of range 0..100"}), 400

        ok, info = move_fader(console_id, value, epoch, seq)
        if not ok:
            # 409 表示语义性拒绝（旧 epoch / 乱序 / 非控台且未被授权），
            # 客户端据此以服务端状态为准重新同步。
            return jsonify(info), 409
        return jsonify(info)

    @app.post("/api/reset")
    def api_reset():
        return jsonify(reset())

    @app.get("/healthz")
    def healthz():
        return "ok"

    return app
