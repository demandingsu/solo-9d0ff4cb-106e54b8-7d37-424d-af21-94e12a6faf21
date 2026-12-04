/* 控制台前端逻辑：
 * - 300ms 轮询服务端权威状态，页面一切以服务端为准。
 * - 推杆动作走串行请求队列，保证“按拖动顺序”到达服务端。
 * - 每个动作携带发出时看到的 epoch；授权/撤回会刷新 epoch，
 *   队列里尚未发出的旧动作在发出前即被作废，已在途的旧动作由服务端拒绝。
 */
(function () {
  "use strict";

  const CONSOLE = window.CONSOLE_ID;
  const $ = (id) => document.getElementById(id);

  const els = {
    role: $("role-badge"),
    brightness: $("brightness"),
    controller: $("controller"),
    pending: $("pending"),
    epoch: $("epoch"),
    lampGlow: $("lamp-glow"),
    fader: $("fader"),
    faderValue: $("fader-value"),
    faderHint: $("fader-hint"),
    btnAuthorize: $("btn-authorize"),
    btnRevoke: $("btn-revoke"),
    log: $("event-log"),
  };

  // 本地视图状态
  let view = null;          // 最近一次服务端状态
  let viewEpoch = -1;       // 已采用的 epoch（用于刷新本地序号基线）
  let seq = 0;              // 本台动作序号，严格递增
  let queue = Promise.resolve(); // 串行 POST 队列
  let dragging = false;
  let lastLogLen = 0;

  function postJSON(url, body) {
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }).then(async (resp) => {
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        const err = new Error(data.error || ("HTTP " + resp.status));
        err.state = data.state;
        throw err;
      }
      return data;
    });
  }

  // 串行化：所有写操作排队发出，保证推杆动作顺序与拖动顺序一致。
  function enqueue(task) {
    const run = queue.then(task, task);
    // 队列本身不因单个任务失败而中断
    queue = run.catch(() => {});
    return run;
  }

  function handleStale(err) {
    els.faderHint.textContent = "有动作因授权变更被服务端作废，已重新同步。";
    if (err && err.state) render(err.state);
  }

  // ---- 推杆 ---------------------------------------------------------------
  function sendFader(value) {
    const epoch = view ? view.epoch : viewEpoch;
    const mySeq = ++seq;
    enqueue(() =>
      postJSON(`/api/console/${CONSOLE}/fader`, {
        value: Number(value),
        epoch,
        seq: mySeq,
      })
        .then(render)
        .catch((err) => {
          if (err.message === "stale epoch" || err.message === "stale seq") {
            handleStale(err);
          } else {
            els.faderHint.textContent = "动作被拒绝：" + err.message;
            if (err.state) render(err.state);
          }
        })
    );
  }

  els.fader.addEventListener("pointerdown", () => { dragging = true; });
  window.addEventListener("pointerup", () => { dragging = false; });
  els.fader.addEventListener("input", (e) => {
    const value = Number(e.target.value);
    els.faderValue.textContent = value.toFixed(1);
    sendFader(value);
  });

  // ---- 授权 / 撤回 --------------------------------------------------------
  els.btnAuthorize.addEventListener("click", () => {
    enqueue(() =>
      postJSON(`/api/console/${CONSOLE}/authorize`, {})
        .then(render)
        .catch((err) => { alert("授权失败：" + err.message); if (err.state) render(err.state); })
    );
  });

  els.btnRevoke.addEventListener("click", () => {
    enqueue(() =>
      postJSON(`/api/console/${CONSOLE}/revoke`, {})
        .then(render)
        .catch((err) => { alert("撤回失败：" + err.message); if (err.state) render(err.state); })
    );
  });

  // ---- 渲染 ---------------------------------------------------------------
  function render(s) {
    if (!s) return;
    const epochChanged = s.epoch !== viewEpoch;
    view = s;
    viewEpoch = s.epoch;
    if (epochChanged) {
      // 新授权周期：序号重新从 0 开始计数（服务端只在同一 epoch 内比较 seq）。
      seq = 0;
      els.faderHint.textContent = "授权版本已更新（epoch=" + s.epoch + "）。";
    }

    els.brightness.textContent = s.brightness.toFixed(1);
    els.controller.textContent = s.controller;
    els.pending.textContent = s.pending ? s.pending : "无";
    els.epoch.textContent = s.epoch;
    els.lampGlow.style.opacity = String(0.15 + (s.brightness / 100) * 0.85);

    const isController = s.controller === CONSOLE;
    const isPending = s.pending === CONSOLE;

    // 角色徽章
    els.role.className = "badge " + (isController ? "badge-ctrl" : isPending ? "badge-pending" : "badge-idle");
    els.role.textContent = isController ? "正在控灯" : isPending ? "已授权·等待接手" : "旁观";

    // 推杆可用性：控台灯与被授权台可推；被授权台在碰到亮度前不会改灯。
    els.fader.disabled = !(isController || isPending);
    if (!dragging) {
      const pos = s.fader_pos[CONSOLE];
      const shown = pos === null || pos === undefined ? s.brightness : pos;
      els.fader.value = shown;
      els.faderValue.textContent = Number(shown).toFixed(1);
    }

    if (isPending) {
      els.faderHint.textContent = "推动推杆，使移动区间碰到当前亮度 " +
        s.brightness.toFixed(1) + "% 即接手（接手瞬间亮度不变）。";
    } else if (isController) {
      els.faderHint.textContent = s.pending
        ? "已授权 " + s.pending + " 接手，等候期间本台仍可调光。"
        : "本台控灯，推杆直接调光。";
    } else {
      els.faderHint.textContent = "本台未获授权，推杆锁定。";
    }

    // 按钮：只有当前控台灯能授权/撤回
    els.btnAuthorize.disabled = !isController;
    els.btnRevoke.disabled = !(isController && s.pending !== null);
    els.btnAuthorize.textContent = isController
      ? "授权 " + (CONSOLE === "A" ? "B" : "A") + " 接手"
      : "授权另一台接手";

    // 增量渲染日志
    const log = s.log || [];
    if (log.length !== lastLogLen) {
      els.log.innerHTML = "";
      for (const entry of log.slice(-20)) {
        const li = document.createElement("li");
        li.className = "log-" + entry.kind;
        li.textContent = entry.message;
        els.log.appendChild(li);
      }
      lastLogLen = log.length;
    }
  }

  function poll() {
    fetch("/api/state")
      .then((r) => r.json())
      .then(render)
      .catch(() => { els.role.textContent = "连接中断，重试中…"; })
      .finally(() => setTimeout(poll, 300));
  }

  poll();
})();
