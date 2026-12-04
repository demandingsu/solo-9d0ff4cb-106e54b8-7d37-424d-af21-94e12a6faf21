# 剧场灯光交接演练（Flask）

两台浏览器控制台（标签页 A / B）共同操作一盏样例灯，演练“授权—推杆接手—撤回/再授权”
的交接流程。所有状态以服务端为准，前端只做展示与输入。

## 启动（Docker Compose）

```bash
docker compose up --build
# 打开 http://localhost:8000 ，在两个标签页分别打开控制台 A、B
docker compose down
```

容器内用 gunicorn **单 worker + 多线程**启动：灯光状态保存在进程内存中，
多 worker 会各自持有一份状态，因此 worker 数必须为 1；状态机内部有 `threading.Lock` 保护。

本地裸跑（不用 Docker）：

```bash
pip install -r requirements.txt
python run.py        # http://127.0.0.1:8000
```

## 操作与规则

1. 初始：控制台 A 控灯，亮度 50%；B 旁观，推杆锁定。
2. A 点“授权 B 接手”后，B 进入“已授权·等待接手”，A 仍是控台灯，**等候期间照常调光**。
3. B 拖动推杆：服务端按动作到达顺序，用本次拖动的闭区间
   `[min(上次位置, 新位置), max(...)]` 与服务端当前亮度比较；
   **区间碰到亮度才接手**，接手瞬间亮度保持不变，之后只有 B 能调光。
4. 快速越过亮度再折回：越过亮度的那一次动作即触发接手，折回动作按序成为新控台的调光。
5. A 撤回授权，或再次授权，都会推进 `epoch`；此前发出、携带旧 epoch 的推杆动作
   即使晚到，也会被服务端丢弃（409 stale epoch），不能接手也不能改灯。
6. 授权后 B 的第一次推杆只建立拖动基线，不与授权前的旧推杆位置拼区间。

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET  | `/` | 落地页，入口到两台控制台 |
| GET  | `/console/<A\|B>` | 单台控制台页面 |
| GET  | `/api/state` | 权威状态：亮度、控台灯、等待台、epoch、推杆位置、事件日志 |
| POST | `/api/console/<id>/authorize` | 当前控台灯授权另一台（epoch+1） |
| POST | `/api/console/<id>/revoke` | 撤回等待中的授权（epoch+1） |
| POST | `/api/console/<id>/fader` | 推杆动作 `{value, epoch, seq}` |
| POST | `/api/reset` | 演练复位 |
| GET  | `/healthz` | 健康检查 |

前端写请求走串行队列保证推杆动作按拖动顺序发出；`seq` 在同一 epoch 内严格递增，
服务端拒绝乱序/重放动作。

## 测试

```bash
python -m unittest -v tests.test_lighting      # 状态机单元测试（13 项）
python tests/http_drill.py http://127.0.0.1:8000  # 真机 HTTP 端到端演练（23 项断言）
```

## 目录结构

```
app/
  __init__.py        Flask 工厂与 HTTP 路由
  lighting.py        交接状态机（与 Web 解耦，可单测）
  templates/         落地页与控制台页
  static/            控制台 JS（轮询+串行请求队列）与样式
tests/
  test_lighting.py   状态机单元测试
  http_drill.py      HTTP 端到端演练脚本（标准库实现）
run.py               本地开发入口
Dockerfile / docker-compose.yml / requirements.txt
```
