# -*- coding: utf-8 -*-
"""状态机单元测试：python -m unittest -v tests.test_lighting"""
import threading
import unittest

from app.lighting import LightingState


class LightingHandoverTests(unittest.TestCase):
    def setUp(self):
        self.s = LightingState()
        # 便于阅读的小助手
        self.reset = self.s.reset
        self.auth = self.s.authorize
        self.revoke = self.s.revoke
        self.move = self.s.move_fader

    # 1. 基本调光：只有控台灯能改亮度
    def test_controller_dims_other_console_rejected(self):
        ok, info = self.move("A", 60, epoch=0, seq=1)
        self.assertTrue(ok)
        self.assertEqual(info["brightness"], 60.0)
        self.assertEqual(info["controller"], "A")

        ok, info = self.move("B", 30, epoch=0, seq=1)
        self.assertFalse(ok)
        self.assertEqual(info["error"], "not authorized")
        # 被拒绝的动作没有改灯
        self.assertEqual(self.s.get_state()["brightness"], 60.0)

    # 2. 授权后：未碰到亮度前不接手、不改灯
    def test_pending_move_without_touch_keeps_controller(self):
        self.move("A", 60, epoch=0, seq=1)
        ok, info = self.auth("A")
        self.assertTrue(ok)
        self.assertEqual(info["pending"], "B")
        self.assertEqual(info["epoch"], 1)

        # 授权后首次移动建立基线，随后在远端小范围移动，区间碰不到亮度 60
        ok, info = self.move("B", 20, epoch=1, seq=1)
        self.assertTrue(ok)
        self.assertEqual(info["controller"], "A")
        self.assertEqual(info["pending"], "B")
        self.assertEqual(info["brightness"], 60.0)
        ok, info = self.move("B", 25, epoch=1, seq=2)
        self.assertTrue(ok)
        self.assertEqual(info["controller"], "A")
        self.assertEqual(info["brightness"], 60.0)

    # 3. 推杆移动区间碰到亮度才接手，接手瞬间亮度不变
    def test_handover_when_interval_touches_brightness(self):
        self.move("A", 60, epoch=0, seq=1)
        self.auth("A")  # epoch=1, pending=B

        # B 先建立基线 25；再推到 55：区间 [25,55] 仍碰不到 60
        self.assertTrue(self.move("B", 25, epoch=1, seq=1)[0])
        ok, info = self.move("B", 55, epoch=1, seq=2)
        self.assertEqual(info["controller"], "A")
        # 继续推到 65：区间 [55,65] 包含 60 -> 接手，亮度仍是 60
        ok, info = self.move("B", 65, epoch=1, seq=3)
        self.assertTrue(ok)
        self.assertEqual(info["controller"], "B")
        self.assertIsNone(info["pending"])
        self.assertEqual(info["brightness"], 60.0)

        # 接手后只有 B 能调光
        ok, info = self.move("B", 70, epoch=1, seq=4)
        self.assertTrue(ok)
        self.assertEqual(info["brightness"], 70.0)
        ok, info = self.move("A", 10, epoch=1, seq=2)
        self.assertFalse(ok)
        self.assertEqual(info["error"], "not authorized")
        self.assertEqual(self.s.get_state()["brightness"], 70.0)

    # 4. 快速越过亮度：越过的那次动作上立即接手（按拖动顺序）
    def test_fast_sweep_across_brightness_handovers_on_crossing_move(self):
        # 亮度 50，B 被授权
        self.auth("A")  # epoch=1
        # 授权后第一次移动只建立基线（即使数值恰好等于亮度也不接手）
        ok, info = self.move("B", 50, epoch=1, seq=1)
        self.assertEqual(info["controller"], "A")
        # 一次大跳到 10：区间 [10,50] 包含当前亮度 50（闭区间，端点也算碰到）
        ok, info = self.move("B", 10, epoch=1, seq=2)
        self.assertTrue(ok)
        self.assertEqual(info["controller"], "B")
        self.assertEqual(info["brightness"], 50.0)  # 接手瞬间不变

    def test_sweep_then_turn_back_follows_drag_order(self):
        """快速越过再折回：越过的那次已接手，折回就是新控台的调光。"""
        self.auth("A")  # epoch=1, 亮度 50
        self.move("B", 48, epoch=1, seq=1)  # 建立基线
        # 48 -> 20：区间 [20,48] 不含 50，不接手
        ok, info = self.move("B", 20, epoch=1, seq=2)
        self.assertEqual(info["controller"], "A")
        self.assertEqual(info["brightness"], 50.0)
        # 折回 20 -> 80：区间 [20,80] 包含 50，在这次动作接手，亮度仍是 50
        ok, info = self.move("B", 80, epoch=1, seq=3)
        self.assertEqual(info["controller"], "B")
        self.assertEqual(info["brightness"], 50.0)
        # 继续拖动 80 -> 66：已是控台，直接调光
        ok, info = self.move("B", 66, epoch=1, seq=4)
        self.assertEqual(info["brightness"], 66.0)

    # 5. 等候授权期间，当前台仍可调光（移动中的“靶亮度”会跟着变）
    def test_controller_can_dim_while_pending(self):
        self.auth("A")  # epoch=1
        self.assertTrue(self.move("A", 70, epoch=1, seq=1)[0])
        info = self.s.get_state()
        self.assertEqual(info["brightness"], 70.0)
        self.assertEqual(info["pending"], "B")
        # B 先建立基线 40；再推到 60：区间 [40,60] 碰不到新亮度 70
        self.assertTrue(self.move("B", 40, epoch=1, seq=1)[0])
        ok, info = self.move("B", 60, epoch=1, seq=2)
        self.assertEqual(info["controller"], "A")
        # A 继续把灯拉低到 55，B 区间 [60,50] 包含 55 -> 接手
        self.assertTrue(self.move("A", 55, epoch=1, seq=2)[0])
        ok, info = self.move("B", 50, epoch=1, seq=3)
        self.assertEqual(info["controller"], "B")
        self.assertEqual(info["brightness"], 55.0)

    # 6. 撤回后旧动作晚到：旧 epoch 动作既不能接手也不能改灯
    def test_revoke_invalidates_inflight_old_actions(self):
        self.auth("A")  # epoch=1, pending=B
        # B 发了一个会接手的动作，但“晚到”——先模拟撤回（epoch 变 2）
        self.revoke("A")
        info = self.s.get_state()
        self.assertIsNone(info["pending"])
        self.assertEqual(info["epoch"], 2)

        # 旧动作（epoch=1）到达：即使区间覆盖亮度也必须被丢弃
        ok, info = self.move("B", 50, epoch=1, seq=1)
        self.assertFalse(ok)
        self.assertEqual(info["error"], "stale epoch")
        st = self.s.get_state()
        self.assertEqual(st["controller"], "A")
        self.assertEqual(st["brightness"], 50.0)
        self.assertTrue(any(e["kind"] == "drop" for e in st["log"]))

    # 7. 再次授权同样作废旧动作（epoch 刷新）
    def test_reauthorize_invalidates_old_actions(self):
        self.auth("A")  # epoch=1
        self.revoke("A")  # epoch=2
        self.auth("A")  # epoch=3，pending=B 再次成立
        # epoch=1 的老动作晚到
        ok, info = self.move("B", 50, epoch=1, seq=1)
        self.assertFalse(ok)
        self.assertEqual(info["error"], "stale epoch")
        # 新 epoch 下的动作正常工作：先建立基线，再用覆盖亮度的区间接手
        ok, info = self.move("B", 30, epoch=3, seq=1)
        self.assertTrue(ok)
        self.assertEqual(info["controller"], "A")
        ok, info = self.move("B", 50, epoch=3, seq=2)
        self.assertTrue(ok)
        self.assertEqual(info["controller"], "B")

    # 8. 乱序/重放防护
    def test_out_of_order_seq_rejected(self):
        self.auth("A")  # epoch=1
        self.assertTrue(self.move("B", 30, epoch=1, seq=5)[0])
        ok, info = self.move("B", 31, epoch=1, seq=3)  # 序号倒退
        self.assertFalse(ok)
        self.assertEqual(info["error"], "stale seq")
        ok, info = self.move("B", 31, epoch=1, seq=5)  # 重复
        self.assertFalse(ok)
        self.assertEqual(info["error"], "stale seq")

    # 9. 非控台灯无权授权/撤回
    def test_only_controller_can_authorize_or_revoke(self):
        ok, info = self.auth("B")
        self.assertFalse(ok)
        self.auth("A")
        ok, info = self.revoke("B")
        self.assertFalse(ok)
        # 没有待处理授权时撤回也失败
        self.revoke("A")
        ok, info = self.revoke("A")
        self.assertFalse(ok)
        self.assertEqual(info["error"], "当前没有等待中的授权")

    # 10. 复位
    def test_reset_restores_initial(self):
        self.move("A", 90, epoch=0, seq=1)
        st = self.reset()
        self.assertEqual(st["brightness"], 50.0)
        self.assertEqual(st["controller"], "A")
        self.assertIsNone(st["pending"])
        self.assertEqual(st["epoch"], 0)

    # 11. 进入新 epoch 后，控台灯序号基线刷新，等候期间仍可正常调光
    def test_controller_seq_resets_on_epoch_change(self):
        self.move("A", 55, epoch=0, seq=1)
        self.move("A", 60, epoch=0, seq=2)
        self.auth("A")  # epoch=1，seq 基线归零
        # 前端在新 epoch 从 seq=1 重新计数，服务端必须接受
        ok, info = self.move("A", 65, epoch=1, seq=1)
        self.assertTrue(ok)
        self.assertEqual(info["brightness"], 65.0)
        self.assertEqual(info["pending"], "B")
        self.revoke("A")  # epoch=2，再次归零
        ok, info = self.move("A", 70, epoch=2, seq=1)
        self.assertTrue(ok)
        self.assertEqual(info["brightness"], 70.0)

    # 12. 并发压力：多线程同时推杆，锁保护下状态必须始终自洽
    def test_concurrent_moves_remain_consistent(self):
        self.auth("A")  # epoch=1, pending=B，亮度 50
        errors: list[Exception] = []

        def worker_a():
            try:
                for i in range(1, 51):
                    self.move("A", 50 + (i % 10), epoch=1, seq=i)
            except Exception as exc:  # pragma: no cover - 并发失败路径
                errors.append(exc)

        def worker_b():
            try:
                for i in range(1, 51):
                    self.move("B", 30 + (i % 20), epoch=1, seq=i)
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        t1 = threading.Thread(target=worker_a)
        t2 = threading.Thread(target=worker_b)
        t1.start(); t2.start(); t1.join(); t2.join()

        self.assertEqual(errors, [])
        st = self.s.get_state()
        # B 的移动区间 [30,49] 永远碰不到 >=50 的亮度（A 在 50..59 调光），
        # 因此控制权应仍在 A，且亮度始终落在合法区间。
        self.assertEqual(st["controller"], "A")
        self.assertGreaterEqual(st["brightness"], 50.0)
        self.assertLessEqual(st["brightness"], 59.0)
        self.assertEqual(st["last_seq"]["A"], 50)
        self.assertEqual(st["last_seq"]["B"], 50)


if __name__ == "__main__":
    unittest.main(verbosity=2)
