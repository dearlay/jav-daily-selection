# 🛡️ JavDB 防风控限速代理 · 实战报告 v1.1.0

> **不改 AVdb 一行代码，给 JavDB 请求套上一层"防封节流阀"。**
> 严格串行 + 右偏抖动 + 信号熔断，宁可慢一点，也别把账号送走。
>
> **v1.1.0 已落地实测**：串联上游出口、信号接口状态机、Fail-Fast 熔断全部联调通过，
> 经代理访问 javdb.com 全链路返回 **200 真实页面**。脚本已开源，就在本目录 👇

[![Python](https://img.shields.io/badge/Python-3%20标准库-3776AB?logo=python&logoColor=white)](#)
[![Dependencies](https://img.shields.io/badge/第三方依赖-零-success)](#)
[![Version](https://img.shields.io/badge/版本-v1.1.0-brightgreen)](#)
[![Lines](https://img.shields.io/badge/代码-957%20行-blue)](#)
[![License](https://img.shields.io/badge/用途-个人自托管-lightgrey)](#)

📄 **开源脚本**：[`javdb-antiban-proxy.py`](./javdb-antiban-proxy.py)（957 行，零第三方依赖，已脱敏）

---

## 📌 一句话总结

在 NAS 宿主机上跑一个零第三方依赖的 Python 前置代理，**只对 JavDB 及其镜像域名的请求限速，其他站点经上游直通**；限速后串联 mihomo 按域名选出口（JavDB 固定新加坡单节点）。AVdb 把代理指到这里之后，刮削节奏被强制压回"像人一样慢"，从源头避开 JavDB 的搜索限流与账号永封。HTTPS 看不到状态码的盲区，用一个本地信号接口补上：AVdb 把请求结果上报回来，代理据此退避/熔断。

---

## 🔥 背景：为什么需要它

用 AVdb 刮 JavDB 的朋友都遇到过这几件事：

| 问题 | 现象 |
|---|---|
| **搜索功能被单独限流** | JavDB 常封的不是整个 IP，而是单独限制该 IP 的"搜索功能"几分钟——页面能开，搜索就是不给结果 |
| **节奏稍快就触发** | 社区实测：5 秒间隔刮 30 个左右就被限搜索，15 秒间隔刮 60 个左右也被限 |
| **账号永封风险** | 官方公告明确：高频自动抓取会直接永久封号，封的是**登录账号**，不是 IP，换 IP 也救不回来 |
| **日本 IP 直接屏蔽** | JavDB 因版权问题屏蔽日本出口 IP，代理线路选错连页面都打不开 |
| **HTTPS 盲区** | AVdb 访问 JavDB 走 HTTPS CONNECT 隧道，中间代理只能看到主机名，看不到 429/403 状态码——事后退避无从触发（v1.1.0 用信号接口解决） |

核心矛盾：AVdb 的刮削速度是为"效率"设计的，JavDB 的风控阈值是为"防机器"设计的。两者之间需要一个缓冲层——而且这个缓冲层**不能改 AVdb 代码**，否则每次 AVdb 升级重建容器都会把补丁冲掉。

---

## 🏗️ 架构（v1.1.0 两层分流、单向串联）

```
┌─────────────┐   ┌───────────────────────────────┐   ┌──────────────────┐
│   AVdb      │   │  javdb-antiban-proxy          │   │  mihomo :7890    │
│  (Docker)   │──▶│  NAS 宿主机 · 0.0.0.0:18080    │──▶│  出口分流         │
│             │   │                               │   │  ├ JavDB → 新加坡 │
│  刮削/订阅   │   │  ① 域名判定：JavDB/镜像？      │   │  │   固定单节点    │
│             │   │     ├─ 是 → 串行限速队列       │   │  ├ 刮削域名→日本线 │
│  结果上报 ──┼──▶│     └─ 否 → 直通转发上游       │   │  └ 115/局域网直连  │
└─────────────┘   │  ② 状态机熔断（信号接口驱动）   │   └──────────────────┘
   /_antiban/*    │  ③ 明文 HTTP 缓存 · JSONL 日志  │
                  └───────────────────────────────┘
                    systemd 托管 · Before=docker
                    状态持久化 · 日志轮转
```

**分工原则**：antiban-proxy 只负责"节奏"（限速 + 熔断），mihomo 只负责"出口"（按域名选线路）。两层单向串联，不绕圈：

- 代理上游写死 `127.0.0.1:7890`（CONNECT 先连上游、再发隧道请求），systemd unit 清空代理环境变量，防止自己把自己绕进去。
- mihomo 规则顶部放行局域网/Docker 网段直连，防止回环。
- **出口选择**：新加坡 > 台湾 > 香港 > 美西。JavDB 单独建 select 策略组**固定 1 个新加坡节点**，禁用 url-test/load-balance——登录态下同一 token 几分钟内跨地区/跨 ASN 跳变，是典型的"账号被盗/爬虫池"特征，绝不能多出口轮换。韩国节点有被误判为日本屏蔽页的实测教训，避开。

**镜像域名全覆盖**：正则判定 `(^|\.)(javdb\d*|jdforrepam|spfcas|hnhr01|blxr5es)\.`，另含 `jav.app`。这一步是踩坑后补的：AVdb 的 JavDB API 实际走 `jdforrepam.com` 等镜像域名，只认 `javdb.com` 的话请求即使走了代理也不会被限速，等于白装。非白名单域名单分钟超 10 次还会打告警日志，防新镜像漏限速。

---

## ⚙️ 策略参数表（v1.1.0 生产默认值）

全部参数可用环境变量覆盖：

| 策略 | 参数 | 默认值 | 说明 |
|---|---|---|---|
| 监听 | `JAVDB_PROXY_PORT` | `0.0.0.0:18080` | 必须监听所有网卡，Docker 容器才能连上（见部署注意） |
| 上游出口 | `JAVDB_UPSTREAM_HOST/PORT` | `127.0.0.1:7890` | 串联 mihomo，由它按域名选出口 |
| 基础间隔 | `JAVDB_BASE_INTERVAL` | **5.5 秒** | 略高于 5 秒整点，避开整点阈值检测 |
| 抖动分布 | — | **右偏分布** | 80% 落在 4.5~7s，20% 落在 8~14s，模拟真人"看图停顿"，消除均匀分布的机器周期特征 |
| 间隔下限 | `JAVDB_MIN_INTERVAL` | **3.8 秒** | 抖动再大也不低于此值 |
| 并发槽位 | `JAVDB_CONCURRENCY` | **1（严格串行）** | 登录态账号核心风险是瞬时并发脉冲；一轮约 70 次请求串行约 6~7 分钟，手动触发完全可接受 |
| 分批休眠 | `JAVDB_BURST_LIMIT` | 每 **35 次**插 1 次 **45~75 秒**休眠 | 打断连续请求窗口，单轮只多休眠 1 次 |
| 退避冷却 | 信号驱动 | **60 → 180 → 600 → 1800 秒** | 频率惩罚窗口常在 10~15 分钟，冷却太短立刻重试容易二次触发更长封禁；带 `Retry-After` 时取较大者 |
| 硬熔断 | 信号驱动 | 地区屏蔽/账号异常 → **HALTED** | 不自动恢复，必须人工 reset，防止死循环刷接口导致封号 |
| 恢复条件 | `JAVDB_SUCCESS_RESET` | 半开探测 + 连续成功 **5 次** | 冷却后先慢启动 10s 间隔，满 5 次才回正常基线 |
| 响应缓存 | `JAVDB_CACHE_TTL` | **6 小时 ±20% 抖动 / 500 条** | 仅明文 HTTP GET；TTL 抖动防集体过期回源风暴 |
| 效果日志 | JSONL | 每请求一行，保留 30 天 | ts/host/status/wait_ms/upstream_ms/bytes_rx/cache_hit/state |
| 状态持久化 | `state.json` | 状态机 + 冷却截止 | 重启恢复熔断/冷却，不会"失忆"后又冲上去 |

**请求量账**：52 位演员增量检查一轮约 60~70 次请求（列表页 52 + 新片详情 5~15），串行 5.5s 基线约 6~7 分钟跑完。慢是故意的——封的是账号，不是 IP。

---

## 🚦 信号接口与状态机（v1.1.0 核心新增）

### 为什么需要它：HTTPS 盲区

不碰 MITM 的前提下，代理对 HTTPS 只能看到 `CONNECT javdb.com:443`，看不到里面的 429/403 和响应体，**事后退避和内容缓存对 HTTPS 流量是死代码**，只有事前限速在起作用。解法：让唯一能看到结果的 AVdb 把结果上报回来。

### 接口协议（复用 18080 端口，不新开端口）

代理监听层区分"普通代理请求"（路径是完整 URL）和"本地路径请求"（`/_antiban/` 开头），天然不冲突。仅允许局域网/Docker 网段来源：

| 端点 | 方法 | 用途 |
|---|---|---|
| `/_antiban/signal` | POST | AVdb 上报本次 JavDB 请求结果 |
| `/_antiban/status` | GET | 查看状态机、剩余冷却、连续成功/失败计数 |
| `/_antiban/reset` | POST | 换完出口节点或重登 token 后，人工解除熔断 |

```json
POST /_antiban/signal
{"host": "javdb.com", "status": 429, "reason": "rate_limit", "retry_after": 120}
```

| reason | 触发场景 | 状态机动作 |
|---|---|---|
| `rate_limit` | 429 / 503 / Cloudflare 质询页 | 指数退避 60→180→600→1800s，状态切 **COOLDOWN** |
| `geo_block` | 日本版权屏蔽页 | 硬熔断 **HALTED**，人工 reset 才恢复 |
| `auth_error` | JD2 token 失效业务码 | 硬熔断 **HALTED**，防反复刷错封号 |
| `ok` | 200 且响应正常 | 恢复期递增成功计数，满 5 次回 **NORMAL** |

### 状态机

```
NORMAL ──35次──▶ 休眠45~75s ──▶ NORMAL
  │ rate_limit
  ▼
COOLDOWN ──冷却到──▶ HALF_OPEN（10s慢启动）──连续5次ok──▶ NORMAL
  ▲                      │ 再遇 rate_limit（冷却翻倍）
  └──────────────────────┘
geo_block / auth_error ──▶ HALTED ──人工 POST /_antiban/reset──▶ NORMAL
```

### Fail-Fast 熔断（关键避坑）

冷却 300 秒时**绝不能在 CONNECT 里 sleep(300)**，否则 AVdb 客户端连接超时报错、触发自身重试，反而把队列打爆。正确做法：

- **HALTED**：直接返回 `503 + X-Antiban-State: HALTED`，逼停 AVdb。
- **COOLDOWN 剩余 ≤15s**：短等后放行。
- **COOLDOWN 剩余 >15s**：快速返回 `503 + Retry-After + X-Antiban-State: COOLDOWN`，不挂死协程。

### AVdb 侧接入（Fire-and-Forget）

在 AVdb 请求 JavDB/JD2 的统一出口加一个非阻塞、短超时、吞异常的上报函数。**大坑**：AVdb 容器配了 `HTTP_PROXY`，上报信号时必须显式绕过代理（httpx 用 `trust_env=False`），否则请求会再进一次代理逻辑：

```python
import httpx

ANTIBAN_SIGNAL_URL = "http://<NAS局域网IP>:18080/_antiban/signal"

async def report_antiban(host: str, status: int, reason: str, retry_after: int = 0):
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=0.5) as client:
            await client.post(ANTIBAN_SIGNAL_URL, json={
                "host": host, "status": status,
                "reason": reason, "retry_after": retry_after,
            })
    except Exception:
        pass  # 信号通道故障绝不影响 AVdb 主流程
```

---

## 🧠 三个关键设计（踩坑换来的）

### 1. 槽位预约 + 锁外睡眠

旧模型在持有全局锁的情况下 `sleep`，所有请求串行排队，队尾要等几十上百秒，远超 AVdb 超时；超时重试又加剧排队，恶性循环。实测：走代理 30 秒零字节，直连 0.84 秒回包——瓶颈不在网络，在排队。新模型锁内只预约槽位时间、立刻释放，睡眠在锁外进行。

### 2. 分批"减速/休眠"而不是硬休息持锁

原设计每 30 个请求硬休息 120 秒且持锁，窗口内请求全部超时。改为减速/休眠后请求继续流动、只是更慢，既起到休息效果，又不堵死队列。

### 3. 缓存只做明文，不碰 MITM

要缓存 HTTPS 就得 MITM 解密、给 AVdb 装自签 CA，这条路明确不走。缓存只对明文 HTTP GET 生效，缓存键用 URL 的 SHA-256（不存明文 URL），TTL 加 ±20% 抖动防集体过期回源风暴。

---

## ✅ 联调实测（2026-12-18，v1.1.0 落地当日）

改造前先核实出两个致命问题，按原样"把 AVdb 改回 18080"会立刻断网：

1. **旧代理没有上游转发**，是直连出网——容器内经 18080 访问 javdb.com **15 秒超时**。这也是它此前待命的真因。
2. **mihomo 把 JavDB 域名送去了日本刮削线**——经 7890 访问 javdb.com **0.24 秒返回 403**，正是日本版权屏蔽。

改造后四步闭环联调，全部通过：

```bash
# 1. 模拟 AVdb 上报一次 429
curl -s -X POST http://<NAS局域网IP>:18080/_antiban/signal \
  -H "Content-Type: application/json" \
  -d '{"host":"javdb.com","status":429,"reason":"rate_limit"}'
# → 状态机切入 COOLDOWN，退避 60s

# 2. 查看状态
curl -s http://<NAS局域网IP>:18080/_antiban/status
# → {"state": "COOLDOWN", "cooldown_remaining": ..., ...}

# 3. 冷却期走代理访问 JavDB，应快速失败而非死等
curl -i -x http://<NAS局域网IP>:18080 https://javdb.com
# → 503 + Retry-After + X-Antiban-State: COOLDOWN（立即返回）

# 4. 人工重置
curl -s -X POST http://<NAS局域网IP>:18080/_antiban/reset
# → 状态回 NORMAL
```

**全链路真实验证**：reset 后经 18080 访问 javdb.com，串联 mihomo 新加坡专线，返回 **200 真实页面**——限速、串联、出口三段全通。

**效果度量**：JSONL 日志已上线，观察周期 14 天（覆盖 5~10 轮手动检查、累计 ≥400 次请求），达标线：零漏流（代理日志与 AVdb 任务日志误差 <1%）、间隔 P50 ≥5.5s / P10 ≥3.8s、403/429/503 占比 <1%、token 连续存活 ≥30 天免验证码。数据积累后再补进本报告，不编数字。

---

## 🚀 部署方法（可复现）

```bash
# 1. 放脚本（仅依赖 Python 3 标准库，本目录已开源）
sudo cp javdb-antiban-proxy.py /usr/local/bin/
sudo mkdir -p /var/lib/javdb-antiban-proxy

# 2. 写 systemd unit（注意 Before=docker 与清空代理环境变量）
sudo tee /etc/systemd/system/javdb-antiban-proxy.service <<'EOF'
[Unit]
Description=JavDB 防风控限速代理 (AVdb 专用)
After=network.target
Before=docker.service
Wants=network.target

[Service]
Environment="HTTP_PROXY="
Environment="HTTPS_PROXY="
Environment="http_proxy="
Environment="https_proxy="
Environment="NO_PROXY=*"
Type=simple
ExecStart=/usr/bin/python3 /usr/local/bin/javdb-antiban-proxy.py \
  --host 0.0.0.0 --port 18080 \
  --log /var/log/javdb-antiban-proxy.log \
  --state /var/lib/javdb-antiban-proxy/state.json
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

# 3. 启动
sudo systemctl daemon-reload
sudo systemctl enable --now javdb-antiban-proxy

# 4. 上游 mihomo：JavDB 域名单独 select 组固定新加坡节点（禁 url-test）
#    规则示例：DOMAIN-SUFFIX,javdb.com,JavDB专线（jdforrepam/spfcas 同理）

# 5. AVdb 代理指向宿主机局域网 IP（见下方大坑）
#    http://<NAS局域网IP>:18080
```

**调参**：全部走环境变量。更保守：`JAVDB_BASE_INTERVAL=8`；上游不是 mihomo 就改 `JAVDB_UPSTREAM_HOST/PORT`。

---

## ⚠️ 注意事项

1. **Docker 的 localhost 大坑**：AVdb 在容器里，容器里的 `127.0.0.1` 指向容器自己。代理必须监听 `0.0.0.0`，AVdb 里必须填**宿主机局域网 IP**。填 `127.0.0.1` 立刻 connection refused，代理日志里一条请求都没有——初版就是这么坏的。
2. **启动时序坑**：unit 里加 `Before=docker.service`，保证代理先于 Docker 起来，避免 AVdb 启动自检连不上 18080 后降级直连。
3. **不要暴露到公网**：代理无鉴权（信号接口仅限局域网来源），只在家庭局域网内可达。别做端口映射、别加隧道路由。
4. **出口与节奏缺一不可**：本代理管节奏，mihomo 管出口。JavDB 屏蔽日本 IP，出口固定新加坡/台湾单节点，绝不轮换。
5. **UA 不要随机轮换**：登录态下 JD2 接口强绑定 token 与客户端特征，保持固定真实的移动端 App UA 远比随机 UA 安全。
6. **慢是故意的**：串行 5.5 秒一个请求，一轮检查 6~7 分钟。想加速先想清楚——封的是账号，不是 IP。
7. **合规边界**：本工具是给自己的账号做访问节奏管理，降低对目标站点的请求压力；请遵守 JavDB 服务条款，勿用于批量抓取或绕过付费/权限限制。

---

## 📜 版本演进

| 版本 | 改动 | 原因 |
|---|---|---|
| v1.0.0 | 初版限速代理 | 填 127.0.0.1 连不上容器外代理，部署即坏 |
| v1.0.2 | 补镜像域名判定（jdforrepam 等） | AVdb 的 JavDB API 不走 javdb.com，只认主域名等于没限速 |
| v1.0.3 | 硬休息 120s → 分批减速 | 硬休息持锁拖死队列，窗口内请求全超时 |
| v1.0.4 | 槽位预约 + 锁外睡眠 + 明文缓存 | 锁内睡眠排队 100 秒+，超时重试恶性循环 |
| **v1.1.0** | **串联上游 mihomo + 信号接口状态机 + Fail-Fast 熔断 + 严格串行/右偏抖动 + JSONL 日志 + Before=docker** | **旧代理直连出网实际不通、HTTPS 盲区退避失效、出口误走日本线被 403** |

---

*报告与脚本来自 2026-12-18 生产环境实测：参数逐项与源码一致，联调四步闭环与全链路 200 均为当日真实验证；14 天效果数据积累中，无实测支撑的数字一律未写入。觉得有用欢迎 Star ⭐，问题留言交流。*
