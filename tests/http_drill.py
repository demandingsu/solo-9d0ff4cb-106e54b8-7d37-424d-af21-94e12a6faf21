# -*- coding: utf-8 -*-
"""HTTP 端到端演练脚本（仅用标准库，可在容器外运行）。

用法：
    python tests/http_drill.py http://127.0.0.1:8000

覆盖重点：
  1. 两台控制台状态一致、谁控灯/等接手/亮度展示正确；
  2. 授权后推杆越过服务端当前亮度 -> 按拖动顺序在越过动作上接手，亮度照旧；
  3. 快速越过再折回的顺序语义；
  4. 撤回后“晚到的旧 epoch 推杆动作”被服务端丢弃，不接手也不改灯；
  5. 再次授权同样作废旧动作。
每一步都打印断言结果，任一断言失败即以非零码退出。
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

PASS, FAIL = "PASS", "FAIL"
results: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    results.append((name, bool(cond), detail))
    print(f"[{PASS if cond else FAIL}] {name}" + (f" —— {detail}" if detail else ""))
    if not cond:
        raise AssertionError(name)


class Client:
    def __init__(self, base: str):
        self.base = base.rstrip("/")

    def _call(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            self.base + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"} if data else {},
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                raw = resp.read().decode()
                try:
                    return resp.status, json.loads(raw)
                except json.JSONDecodeError:
                    return resp.status, raw
        except urllib.error.HTTPError as e:
            raw = e.read().decode()
            try:
                return e.code, json.loads(raw)
            except json.JSONDecodeError:
                return e.code, raw

    def state(self):
        return self._call("GET", "/api/state")[1]

    def reset(self):
        return self._call("POST", "/api/reset")[1]

    def authorize(self, c):
        return self._call("POST", f"/api/console/{c}/authorize", {})

    def revoke(self, c):
        return self._call("POST", f"/api/console/{c}/revoke", {})

    def fader(self, c, value, epoch, seq):
        return self._call("POST", f"/api/console/{c}/fader",
                          {"value": value, "epoch": epoch, "seq": seq})


def main(base: str) -> int:
    cli = Client(base)

    print("== 0. 健康检查与复位 ==")
    status, body = cli._call("GET", "/healthz")
    check("healthz 返回 200", status == 200 and body == "ok")
    st = cli.reset()
    check("复位后 A 控灯、亮度 50、无等待", st["controller"] == "A"
          and st["brightness"] == 50 and st["pending"] is None and st["epoch"] == 0)

    print("== 1. 基本调光与越权拒绝 ==")
    _, st = cli.fader("A", 60, epoch=0, seq=1)
    check("A 推杆调光到 60", st["brightness"] == 60 and st["controller"] == "A")
    code, body = cli.fader("B", 10, epoch=0, seq=1)
    check("未授权的 B 推杆被 409 拒绝且不改灯",
          code == 409 and body["error"] == "not authorized"
          and cli.state()["brightness"] == 60)

    print("== 2. 授权后未碰到亮度不接手 ==")
    _, st = cli.authorize("A")
    epoch = st["epoch"]
    check("授权后 pending=B 且 epoch+1", st["pending"] == "B" and epoch == 1)
    # 授权后第一次移动只建立拖动基线，不参与接手判定
    _, st = cli.fader("B", 50, epoch=epoch, seq=1)
    check("B 首次移动仅建立基线，不接手",
          st["controller"] == "A" and st["pending"] == "B")
    _, st = cli.fader("B", 20, epoch=epoch, seq=2)
    check("B 推到 20（区间 [20,50] 不含 60）不接手、不改灯",
          st["controller"] == "A" and st["pending"] == "B" and st["brightness"] == 60)

    print("== 3. 推杆越过当前亮度 -> 在越过动作上接手，亮度照旧 ==")
    # B 从 20 快速推到 65：区间 [20,65] 包含亮度 60
    _, st = cli.fader("B", 65, epoch=epoch, seq=3)
    check("移动区间碰到 60 即接手", st["controller"] == "B" and st["pending"] is None)
    check("接手瞬间亮度保持 60 不变", st["brightness"] == 60,
          f"实际 {st['brightness']}")
    _, st = cli.fader("B", 75, epoch=epoch, seq=4)
    check("接手后 B 可调光到 75", st["brightness"] == 75)
    code, body = cli.fader("A", 5, epoch=epoch, seq=2)
    check("旧控台 A 的动作被拒且灯不变",
          code == 409 and cli.state()["brightness"] == 75)

    print("== 4. 快速越过再折回：按拖动顺序处理 ==")
    cli.reset()
    _, st = cli.authorize("A")
    epoch = st["epoch"]  # 1
    _, st = cli.fader("B", 52, epoch=epoch, seq=1)  # 建立基线
    # B 大跳到 15：区间 [15,52] 覆盖亮度 50，在该动作接手
    _, st = cli.fader("B", 15, epoch=epoch, seq=2)
    check("快速越过：越过动作即接手", st["controller"] == "B"
          and st["brightness"] == 50)
    # 折回 15->80：已是控台，直接调光
    _, st = cli.fader("B", 80, epoch=epoch, seq=3)
    check("折回动作按序成为新控台调光（80）",
          st["brightness"] == 80 and st["controller"] == "B")

    print("== 5. 撤回授权后，旧动作晚到必须作废 ==")
    cli.reset()
    _, st = cli.authorize("A")
    old_epoch = st["epoch"]  # 1
    _, st = cli.revoke("A")
    check("撤回后无 pending 且 epoch 再 +1", st["pending"] is None and st["epoch"] == old_epoch + 1)
    # 模拟 B 在授权期间发出、网络延迟到撤回后才到达的动作（区间本可接手）
    code, body = cli.fader("B", 50, epoch=old_epoch, seq=1)
    st = cli.state()
    check("晚到的旧 epoch 动作被 409/stale epoch 丢弃",
          code == 409 and body["error"] == "stale epoch")
    check("旧动作既未接手也未改灯",
          st["controller"] == "A" and st["brightness"] == 50 and st["pending"] is None)
    check("日志记录了丢弃事件", any(e["kind"] == "drop" for e in st["log"]))

    print("== 6. 再次授权同样作废旧动作，新动作正常 ==")
    _, st = cli.authorize("A")  # epoch=3
    new_epoch = st["epoch"]
    code, _ = cli.fader("B", 48, epoch=old_epoch, seq=2)  # 更老的动作晚到
    check("再次授权后更老 epoch 的动作仍被丢弃", code == 409)
    _, st = cli.fader("B", 45, epoch=new_epoch, seq=1)  # 建立基线
    check("新 epoch 首次移动只建基线", st["controller"] == "A")
    _, st = cli.fader("B", 50, epoch=new_epoch, seq=2)  # 区间 [45,50] 含亮度 50
    check("新 epoch 动作区间碰到亮度可正常接手",
          st["controller"] == "B" and st["brightness"] == 50)

    print("== 7. 等候期间当前台仍可调光 ==")
    cli.reset()
    _, st = cli.authorize("A")
    epoch = st["epoch"]
    _, st = cli.fader("A", 33, epoch=epoch, seq=1)
    check("等候中 A 调光到 33 生效", st["brightness"] == 33 and st["pending"] == "B")
    _, st = cli.fader("B", 40, epoch=epoch, seq=1)  # 首次移动建立基线
    check("B 首次移动建立基线，继续等待", st["controller"] == "A" and st["pending"] == "B")
    _, st = cli.fader("B", 30, epoch=epoch, seq=2)  # 区间 [40,30] 含 33
    check("B 新区间碰到 33 后接手，亮度照旧",
          st["controller"] == "B" and st["brightness"] == 33)

    total = len(results)
    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\n演练结果：{passed}/{total} 项通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    base_url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
    try:
        sys.exit(main(base_url))
    except AssertionError as exc:
        print(f"\n演练中断于失败断言：{exc}", file=sys.stderr)
        sys.exit(2)
