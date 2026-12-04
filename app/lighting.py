# -*- coding: utf-8 -*-
"""灯光交接核心状态机（与 Flask 解耦，便于单元测试）。

状态：
    brightness  当前灯光亮度 0..100
    controller  当前控台灯 id（只有它能直接改亮度）
    pending     被授权、等待接手的台灯 id；None 表示没有待处理授权
    epoch       授权版本号：每次“授权 / 撤回 / 再次授权”都 +1。
                推杆动作必须携带发出时看到的 epoch，不一致即视为过期动作。
    fader_pos   每台灯自己推杆的最后已知位置（用于求拖动区间）；
                None 表示刚被授权、尚未产生授权后的第一次移动（无基线）
    last_seq   每台灯已处理的最大动作序号（防网络乱序/重放）
    log        最近的事件日志（便于页面与测试核对“按拖动顺序处理”）

接手判定（move_fader）：
    台灯 X 被授权（pending == X）时，其一次推杆动作由 last -> new。
    若闭区间 [min(last, new), max(last, new)] 包含服务端当前亮度，
    即视为“移动区间碰到灯光亮度”，立即接手：
        controller=X, pending=None，且接手这一刻亮度保持不变。
    这样“快速越过再折回”也按动作到达顺序逐段判定：
    越过的那次动作若已覆盖亮度，就在那次动作上接手。
"""
from __future__ import annotations

import threading
from collections import deque
from typing import Any

CONSOLES = ("A", "B")
INITIAL_BRIGHTNESS = 50.0
LOG_LIMIT = 60


class LightingState:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    # ---- 内部辅助 -------------------------------------------------------
    def _snapshot_locked(self) -> dict[str, Any]:
        return {
            "brightness": round(self.brightness, 2),
            "controller": self.controller,
            "pending": self.pending,
            "epoch": self.epoch,
            "fader_pos": dict(self.fader_pos),
            "last_seq": dict(self.last_seq),
            "log": list(self.log),
        }

    def _log_locked(self, kind: str, message: str, **extra: Any) -> None:
        entry = {"kind": kind, "message": message}
        entry.update(extra)
        self.log.append(entry)
        if len(self.log) > LOG_LIMIT:
            self.log.popleft()

    # ---- 对外操作 -------------------------------------------------------
    def reset(self) -> dict[str, Any]:
        with self._lock:
            self.brightness: float = INITIAL_BRIGHTNESS
            self.controller: str = "A"
            self.pending: str | None = None
            self.epoch: int = 0
            # 控台灯 A 有基线；B 初始未授权，无基线。
            self.fader_pos: dict[str, float | None] = {"A": INITIAL_BRIGHTNESS, "B": None}
            self.last_seq: dict[str, int] = {c: 0 for c in CONSOLES}
            self.log: deque[dict[str, Any]] = deque(maxlen=LOG_LIMIT)
            self._log_locked("reset", "演练复位：A 控灯，亮度 50")
            return self._snapshot_locked()

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            return self._snapshot_locked()

    def authorize(self, console_id: str) -> tuple[bool, Any]:
        """当前控台灯把接手权授予另一台（重复授权也会刷新 epoch）。"""
        with self._lock:
            if console_id != self.controller:
                return False, {"error": "只有当前控台灯可以授权", "state": self._snapshot_locked()}
            target = next(c for c in CONSOLES if c != console_id)
            self.epoch += 1
            self.pending = target
            # 被授权台的推杆基线作废：授权之后的第一次移动只建立基线，
            # 不与授权前的旧位置拼区间，避免“未拖就接手”。
            self.fader_pos[target] = None
            # seq 只在同一 epoch 内比较；进入新 epoch，两台序号基线都归零。
            self.last_seq = {c: 0 for c in CONSOLES}
            self._log_locked(
                "authorize",
                f"{console_id} 授权 {target} 接手（epoch={self.epoch}）",
                epoch=self.epoch,
                by=console_id,
                target=target,
            )
            return True, self._snapshot_locked()

    def revoke(self, console_id: str) -> tuple[bool, Any]:
        """撤回待处理授权（只有当前控台灯、且确有授权在等待时可撤回）。"""
        with self._lock:
            if console_id != self.controller:
                return False, {"error": "只有当前控台灯可以撤回", "state": self._snapshot_locked()}
            if self.pending is None:
                return False, {"error": "当前没有等待中的授权", "state": self._snapshot_locked()}
            target = self.pending
            self.pending = None
            self.epoch += 1
            # 新 epoch 作废所有在途旧动作，两台序号基线一并归零。
            self.last_seq = {c: 0 for c in CONSOLES}
            self._log_locked(
                "revoke",
                f"{console_id} 撤回对 {target} 的授权（epoch={self.epoch}）",
                epoch=self.epoch,
                by=console_id,
                target=target,
            )
            return True, self._snapshot_locked()

    def move_fader(
        self, console_id: str, value: float, epoch: int, seq: int
    ) -> tuple[bool, dict[str, Any]]:
        """处理一次推杆动作。返回 (是否接受, 状态或错误信息)。"""
        with self._lock:
            # 1) 过期 epoch：撤回 / 再次授权之前发出的动作，晚到也直接丢弃。
            if epoch != self.epoch:
                self._log_locked(
                    "drop",
                    f"丢弃 {console_id} 的过期动作 epoch={epoch}（当前 {self.epoch}）",
                    console=console_id,
                    stale_epoch=epoch,
                )
                return False, {"error": "stale epoch", "state": self._snapshot_locked()}

            # 2) 乱序 / 重放防护：同一台灯序号必须严格递增。
            if seq <= self.last_seq[console_id]:
                self._log_locked(
                    "drop",
                    f"丢弃 {console_id} 的乱序/重复动作 seq={seq}（已处理到 {self.last_seq[console_id]}）",
                    console=console_id,
                    seq=seq,
                )
                return False, {"error": "stale seq", "state": self._snapshot_locked()}

            last = self.fader_pos[console_id]
            self.last_seq[console_id] = seq
            self.fader_pos[console_id] = value

            # 3) 被授权台：按拖动顺序检查移动区间是否碰到当前亮度。
            if self.pending == console_id:
                # 授权后的第一次移动没有历史基线，只记录起点，不判定接手。
                if last is None:
                    self._log_locked(
                        "wait",
                        f"{console_id} 授权后首次推杆到 {value:.1f}，建立拖动基线，继续等待",
                        console=console_id,
                    )
                    return True, self._snapshot_locked()

                lo, hi = min(last, value), max(last, value)
                if lo <= self.brightness <= hi:
                    # 接手：控制权转移，亮度在接手这一刻保持不变。
                    previous = self.controller
                    self.controller = console_id
                    self.pending = None
                    self._log_locked(
                        "handover",
                        f"{console_id} 推杆区间 [{lo:.1f}, {hi:.1f}] 碰到亮度 "
                        f"{self.brightness:.1f}，自 {previous} 接手（亮度不变，epoch={epoch}）",
                        console=console_id,
                        previous=previous,
                        at_brightness=round(self.brightness, 2),
                        epoch=epoch,
                    )
                    return True, self._snapshot_locked()

                # 还没碰到亮度：只记录推杆位置，不接手、不改灯。
                self._log_locked(
                    "wait",
                    f"{console_id} 推杆 {last:.1f}->{value:.1f}，区间 [{lo:.1f}, {hi:.1f}] "
                    f"未碰到亮度 {self.brightness:.1f}，继续等待",
                    console=console_id,
                )
                return True, self._snapshot_locked()

            # 4) 控台灯：直接调光（等候授权期间也照常可调）。
            if console_id == self.controller:
                self.brightness = value
                self._log_locked(
                    "dim",
                    f"{console_id} 调光 {last:.1f}->{value:.1f}",
                    console=console_id,
                    brightness=round(value, 2),
                    epoch=epoch,
                )
                return True, self._snapshot_locked()

            # 5) 既不是控台灯、也没有待处理授权：拒绝（仍记录其推杆位置）。
            self._log_locked(
                "reject",
                f"{console_id} 未获授权，推杆动作不生效",
                console=console_id,
            )
            return False, {"error": "not authorized", "state": self._snapshot_locked()}


state = LightingState()

# 模块级便捷函数（供路由层调用）
get_state = state.get_state
authorize = state.authorize
revoke = state.revoke
move_fader = state.move_fader
reset = state.reset
