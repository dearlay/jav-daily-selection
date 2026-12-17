#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
JavDB 防风控限速代理 (JavDB Anti-Ban Rate-Limiting Forward Proxy)
================================================================
用途:
    放在 NAS 本机上做一个前置代理, 只对 JavDB (javdb.com 及镜像域名)
    的请求做限速, 其他站点的请求原样直通、零延迟。
    AVdb 把代理指到这里之后, 它去 JavDB 刮削就不会因为读太快
    触发 JavDB 的风控 (搜索功能限流 / 403 / 账号永封)。

为什么是代理而不是改 AVdb 代码:
    - 不改 AVdb 任何代码, AVdb 升级重建容器也不会把它冲掉。
    - 脚本放在 NAS 主机上 (/usr/local/bin), 不在容器里, 容器重建不影响它。
    - 随时可以停用: 把 AVdb 的代理设置改回去就行。

风控逻辑 (依据 JavDB 社区实测):
    - JavDB 常封的不是整个 IP, 而是单独限制该 IP 的"搜索功能"几分钟。
    - 实测 5 秒间隔刮 30 个左右就被限搜索, 15 秒间隔刮 60 个左右也被限。
    - 官方公告: 高频自动抓取会直接永久封号 (封的是登录账号, 不是 IP)。
    - 所以策略是: 保守间隔 + 分批休息 + 遇 429/403/503 立刻指数退避,
      宁可慢, 也别把节奏压回高频 (防封优先)。

默认参数 (均可用命令行参数或环境变量覆盖):
    监听              0.0.0.0:18080 (监听所有网卡, 必须这样 Docker 容器才能连上;
                      只监听 127.0.0.1 的话容器里的 127.0.0.1 指向容器自己,
                      根本连不到宿主机上的代理, 详见下方"部署注意")
    基础间隔          5.0 秒, 抖动 ±30% (实际约 3.5~6.5 秒), 下限 3.5 秒
    并发              v1.0.4 新增: 默认 3, 即每 5 秒放 3 个 JavDB 请求
                      (平均每 1.67 秒一个), 队列消耗速度是串行的 3 倍。
                      环境变量 JAVDB_CONCURRENCY 可调 (1 回到串行)。
    分批减速          每 30 个 JavDB 请求后进入慢速模式, 间隔升到 8.0 秒,
                      持续 30 个请求后恢复 5.0 秒 (v1.0.3 改动: 原先是硬休息
                      120 秒, 期间持有全局锁拖住所有请求, 超过 AVdb 的
                      5s/20s 超时导致休息窗口内请求全部失败; 改为减速后
                      请求继续流动只是更慢, 既防风控又不堵死)
                      v1.0.4 修正: 慢速轮结束时 burst_count 没有清零,
                      导致之后永远停在 8 秒; 现在恢复"30 快 + 30 慢"循环。
    响应缓存          v1.0.4 新增: 明文 HTTP GET 的 200 响应按 URL 缓存,
                      默认 TTL 6 小时, 上限 500 条, 命中直接返回不占槽位。
                      限制: AVdb 的 JavDB API 走 HTTPS (CONNECT 隧道),
                      代理看不到内容无法缓存; HTTPS 提速靠并发 + 槽位预约。
    遇 429/403/503    计数 +1, 间隔翻倍 (上限 30 秒),
                      冷却 = min(300, 60 * 2^(次数-1)) 秒 (60/120/240/300)
    连续成功 5 次     计数清零, 间隔恢复到基础值附近
    非 JavDB 请求     不限速, 直接转发

v1.0.4 核心改动 (2026-12-10, 实测批准 2-3 并发):
    1. 槽位预约 + 锁外睡眠: 锁内只算槽位时间, 睡眠在锁外并行进行,
       多个请求各睡各的, 互不阻塞。旧模型锁内睡眠导致队尾等 100 秒以上。
    2. 允许多并发: 默认 3, 槽位间距 = 间隔 / 并发数。
    3. 明文 HTTP GET 响应缓存 (见上)。

部署注意 (Docker 容器访问宿主机代理):
    AVdb 跑在 Docker 容器里, 容器有自己独立的 localhost。
    容器里的 127.0.0.1 指向容器自己, 不是宿主机。
    所以:
    - 代理必须监听 0.0.0.0 (或宿主机局域网 IP), 不能只监听 127.0.0.1。
    - AVdb 里填的代理地址必须用宿主机局域网 IP, 例如
      http://192.168.1.10:18080, 不能填 http://127.0.0.1:18080。
    - 填 127.0.0.1 的话, AVdb 连的是容器自己的 18080 端口, 那里什么
      都没有, 会立刻 connection refused, AVdb 报 connection_error /
      ProxyError, 而代理日志里一条请求都没有 (v1.0.0 就是这么坏的)。
    代理只在家庭局域网内可达, 不要把它暴露到公网。

JavDB 域名判定:
    主机名含 "javdb" 即视为 JavDB (javdb.com、javdb565.com、app.javdb581.com、
    jav.app 等镜像都在内)。HTTPS 用 CONNECT 隧道, 代理只能看到主机名、
    看不到路径, 所以对 JavDB 一律按最保守的策略限速 (不区分搜索页和详情页)。
    v1.0.2 新增: AVdb 的 JavDB API 默认走 jdforrepam.com (而非 javdb.com),
    且 AVdb 绕过名单里还有 tp.spfcas.com 等镜像域名, 所以这些域名
    也一律按 JavDB 限速, 否则 AVdb 的 JavDB 请求即使走了代理也不会被限速。

依赖: 仅 Python 3 标准库, 零第三方包。
运行: python3 javdb-antiban-proxy.py [--port 18080] [--log FILE] [--state FILE]
日志: 记录每次 JavDB 请求的等待时间、状态码和退避事件, 不记录完整 URL
      查询串, 不记录任何账号/密码。
"""

import argparse
import hashlib
import http.client
import http.server
import ipaddress
import logging.handlers
import json
import logging
import os
import random
import re
import select
import socket
import socketserver
import sys
import threading
import time
import urllib.parse

VERSION = "1.1.0"

# ---------------------------------------------------------------------------
# 配置 (命令行参数优先, 其次环境变量, 最后默认值)
# ---------------------------------------------------------------------------

def _env_float(name, default):
    try:
        return float(os.environ[name])
    except (KeyError, ValueError):
        return default

def _env_int(name, default):
    try:
        return int(os.environ[name])
    except (KeyError, ValueError):
        return default


class Config:
    def __init__(self, args):
        # 默认监听 0.0.0.0: Docker 容器里的 127.0.0.1 指向容器自己,
        # 只有监听 0.0.0.0 (或宿主机局域网 IP), 容器才能通过宿主机局域网 IP 连上。
        self.host = args.host or os.environ.get("JAVDB_PROXY_HOST", "0.0.0.0")
        self.port = args.port or _env_int("JAVDB_PROXY_PORT", 18080)
        self.base_interval = _env_float("JAVDB_BASE_INTERVAL", 5.5)
        self.min_interval = _env_float("JAVDB_MIN_INTERVAL", 3.8)
        self.max_interval = _env_float("JAVDB_MAX_INTERVAL", 30.0)
        self.jitter = _env_float("JAVDB_JITTER", 0.30)
        self.burst_limit = _env_int("JAVDB_BURST_LIMIT", 35)
        self.burst_rest = _env_float("JAVDB_BURST_REST", 120.0)
        self.burst_rest_jitter = _env_float("JAVDB_BURST_REST_JITTER", 30.0)
        # v1.0.3: 慢速模式间隔。分批休息改成分批减速后, 每 burst_limit 个
        # 请求后间隔升到该值, 持续 burst_limit 个请求后恢复基础间隔。
        # 默认 8.0 秒 (基础 5.0 秒的 1.6 倍): 单次等待上限约 10.4 秒
        # (8.0 * 1.3 抖动), 在 AVdb 20 秒读取超时内容忍范围, 又比 5 秒
        # 明显更慢, 起到休息效果。不要设得太高, 否则单次等待会顶到超时。
        self.slow_interval = _env_float(
            "JAVDB_SLOW_INTERVAL", self.base_interval * 1.6)
        # v1.0.4: 并发槽位数。槽位按 interval / concurrency 的间距排列,
        # 默认 3 表示每 5 秒放 3 个 JavDB 请求 (平均每 1.67 秒一个),
        # 队列消耗速度是串行的 3 倍。实测于 2026-12-10 批准 2-3 并发。
        # 风险: 并发越高越容易触发 JavDB 限流, 遇 429/403/503 仍会指数
        # 退避 + 冷却, 发现限流频繁时把该值调回 1。
        self.concurrency = max(1, _env_int("JAVDB_CONCURRENCY", 1))
        # v1.0.4: 明文 HTTP GET 响应缓存 TTL (秒), 默认 6 小时。
        # 只对明文 HTTP 生效; HTTPS 走 CONNECT 隧道, 代理看不到内容,
        # 无法缓存 (见 ResponseCache 的说明)。设为 0 可关闭缓存。
        self.cache_ttl = _env_float("JAVDB_CACHE_TTL", 21600.0)
        self.cache_max_entries = _env_int("JAVDB_CACHE_MAX_ENTRIES", 500)
        self.cooldown_base = _env_float("JAVDB_COOLDOWN_BASE", 60.0)
        self.cooldown_max = _env_float("JAVDB_COOLDOWN_MAX", 1800.0)
        self.upstream_host = os.environ.get("JAVDB_UPSTREAM_HOST", "127.0.0.1")
        self.upstream_port = _env_int("JAVDB_UPSTREAM_PORT", 7890)
        self.success_reset = _env_int("JAVDB_SUCCESS_RESET", 5)
        self.slow_ms = _env_float("JAVDB_SLOW_MS", 2500.0)
        self.log_file = args.log or os.environ.get(
            "JAVDB_PROXY_LOG", "/var/log/javdb-antiban-proxy.log")
        self.state_file = args.state or os.environ.get(
            "JAVDB_PROXY_STATE", "/var/lib/javdb-antiban-proxy/state.json")


# ---------------------------------------------------------------------------
# JavDB 域名判定
# ---------------------------------------------------------------------------

_JAVDB_RE = re.compile(r"(^|\.)(javdb\d*|jdforrepam|spfcas|hnhr01|blxr5es)\.", re.IGNORECASE)

# AVdb 的 JavDB API 默认走的镜像域名 (见 AVdb /app/app/core/config.py
# 的绕过名单)。这些域名不含 "javdb", 但同样是 JavDB 的请求, 必须限速。
_JAVDB_API_HOSTS = {
    "jdforrepam.com",
    "tp.spfcas.com",
}
_JAVDB_API_SUFFIXES = (
    ".jdforrepam.com",
    ".spfcas.com",
    ".hnhr01.com",
    ".blxr5es.com",
)


def is_javdb_host(host):
    """主机名含 javdb 即视为 JavDB (含 javdb.com、javdb565.com、app.javdb581.com、jav.app)。
    v1.0.2: 再加上 AVdb JavDB API 用的镜像域名 jdforrepam.com / tp.spfcas.com
    及其后缀域名, 否则 AVdb 的 JavDB 请求走了代理也不会被限速。"""
    if not host:
        return False
    host = host.split(":")[0].strip().lower()
    if host == "jav.app":
        return True
    if host in _JAVDB_API_HOSTS:
        return True
    if any(host.endswith(suffix) for suffix in _JAVDB_API_SUFFIXES):
        return True
    return bool(_JAVDB_RE.search(host))


# ---------------------------------------------------------------------------
# 限速器 (v1.0.4: 槽位预约 + 锁外睡眠 + 多并发)
# ---------------------------------------------------------------------------
# 旧模型 (v1.0.3 及之前) 的问题: wait_before() 在持有全局锁的情况下
# sleep, 导致所有 JavDB 请求串行排队, 队尾请求要等几十上百秒, 远超
# AVdb 的 5s/20s 超时, 超时后重试又加剧排队, 恶性循环 (2026-12-10
# 实测: 走代理 30 秒零字节, 直连 0.84 秒即回包, 瓶颈就在排队)。
#
# 新模型:
# - 锁内只做一件事: 预约一个"槽位" (算出本请求可以开始的时间),
#   然后立刻释放锁。睡眠在锁外进行, 多个请求可以并行睡眠, 各自到点
#   醒来, 互不阻塞。锁不再是瓶颈。
# - 槽位按 interval / concurrency 的间距排列, 默认 3 并发, 即每 5 秒
#   放 3 个 JavDB 请求 (平均每 1.67 秒一个), 队列消耗速度是串行的
#   3 倍, 队尾等待大幅缩短 (第 12 个请求约等 20 秒, 刚好卡在 AVdb
#   读取超时边缘; 串行时第 4 个请求就已经超时)。
# - 冷却期 (遇 429/403/503 后) 仍会推迟槽位; 睡眠中每 0.5 秒复查
#   一次冷却, 防止冷却期间已有预约的请求提前冲出去。
# - 修正 v1.0.3 的一个 bug: 慢速轮结束后 burst_count 没有清零,
#   导致之后永远停在慢速模式 (8 秒) 不再恢复。v1.0.4 在慢速轮结束时
#   把 burst_count 也清零, 恢复"30 个 @5s + 30 个 @8s"的循环。

class RateLimiter:
    def __init__(self, cfg, log):
        self.cfg = cfg
        self.log = log
        self.lock = threading.Lock()
        self.interval = cfg.base_interval
        self.concurrency = max(1, int(getattr(cfg, "concurrency", 1)))
        self.next_slot = 0.0         # 下一个可用槽位的时间 (单调时钟)
        self.strikes = 0             # 连续被限流/错误的次数
        self.success_run = 0         # 连续成功次数
        self.burst_count = 0         # 本轮已放行的 JavDB 请求数
        self.slow_remaining = 0      # 慢速模式剩余请求数, 0 表示不在慢速模式
        self.cooldown_until = 0.0    # 冷却截止时间 (单调时钟), 0 表示无冷却
        self.state = "NORMAL"        # NORMAL/SLOW/HALF_OPEN/COOLDOWN/HALTED
        self.slow_until = 0.0
        self.pending_rest = 0.0
        self.host_hits = {}          # 非白名单域名高频告警: host -> [timestamps]
        self._load_state()

    # -- 状态持久化 ---------------------------------------------------------
    def _load_state(self):
        try:
            with open(self.cfg.state_file, "r", encoding="utf-8") as f:
                st = json.load(f)
            self.interval = float(st.get("interval", self.cfg.base_interval))
            self.strikes = int(st.get("strikes", 0))
            if st.get("state") == "HALTED":
                self.state = "HALTED"
            cd = float(st.get("cooldown_until_epoch", 0) or 0)
            if cd > time.time():
                self.cooldown_until = time.monotonic() + (cd - time.time())
                self.state = "COOLDOWN"
            self.log.info("已恢复上次状态: interval=%.1fs strikes=%d (来自 %s)",
                          self.interval, self.strikes, self.cfg.state_file)
        except (OSError, ValueError, TypeError):
            pass  # 无旧状态就从默认值开始

    def _save_state(self):
        try:
            d = os.path.dirname(self.cfg.state_file)
            if d:
                os.makedirs(d, exist_ok=True)
            tmp = self.cfg.state_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"interval": self.interval,
                           "strikes": self.strikes,
                           "state": self.state,
                           "cooldown_until_epoch": (time.time() + max(0.0, self.cooldown_until - time.monotonic())) if self.cooldown_until else 0,
                           "saved_at": time.time()}, f)
            os.replace(tmp, self.cfg.state_file)
        except OSError:
            pass  # 状态存不住不影响限速本身

    def _jittered(self, base):
        # 右偏分布: 80% 落在 4.5~7s, 20% 落在 8~14s (模拟真人看图停顿),
        # 按 base/5.5 缩放, 下限 min_interval。
        scale = base / 5.5 if base else 1.0
        if random.random() < 0.8:
            v = random.uniform(4.5, 7.0) * scale
        else:
            v = random.uniform(8.0, 14.0) * scale
        return max(self.cfg.min_interval, v)

    # -- 状态机 (v1.1.0 信号接口) ------------------------------------------
    def check_state(self):
        with self.lock:
            now = time.monotonic()
            if self.state == "HALTED":
                return ("HALTED", 0.0)
            if self.cooldown_until > now:
                self.state = "COOLDOWN"
                return ("COOLDOWN", self.cooldown_until - now)
            if self.state == "COOLDOWN":
                self.state = "HALF_OPEN"
                self.success_run = 0
                self.log.warning("冷却结束, 进入 HALF_OPEN 半开探测 (慢启动 10s 间隔, 连续成功 %d 次恢复)", self.cfg.success_reset)
            if self.slow_until > now:
                return ("SLOW", self.slow_until - now)
            if self.state == "SLOW":
                self.state = "NORMAL"
            return (self.state, 0.0)

    def signal(self, reason, status=None, retry_after=0):
        with self.lock:
            if reason == "rate_limit":
                self.strikes += 1
                self.success_run = 0
                steps = [60.0, 180.0, 600.0, 1800.0]
                cool = steps[min(self.strikes - 1, len(steps) - 1)]
                try:
                    cool = max(cool, float(retry_after or 0))
                except (TypeError, ValueError):
                    pass
                cool = min(cool, self.cfg.cooldown_max) if cool <= self.cfg.cooldown_max else cool
                self.cooldown_until = time.monotonic() + cool
                self.state = "COOLDOWN"
                self.log.warning("信号 rate_limit status=%s: 退避冷却 %.0fs (连续触发 %d 次)", status, cool, self.strikes)
            elif reason in ("geo_block", "auth_error"):
                self.state = "HALTED"
                self.success_run = 0
                self.log.warning("信号 %s status=%s: 硬熔断 HALTED, 需人工 POST /_antiban/reset 解除", reason, status)
            elif reason == "ok":
                if self.state in ("HALF_OPEN", "SLOW", "COOLDOWN"):
                    self.success_run += 1
                    if self.success_run >= self.cfg.success_reset:
                        self.state = "NORMAL"
                        self.strikes = 0
                        self.success_run = 0
                        self.cooldown_until = 0.0
                        self.interval = self.cfg.base_interval
                        self.log.info("连续成功 %d 次, 状态恢复 NORMAL", self.cfg.success_reset)
            self._save_state()
            return self._status_locked()

    def reset(self):
        with self.lock:
            self.state = "NORMAL"
            self.strikes = 0
            self.success_run = 0
            self.cooldown_until = 0.0
            self.slow_until = 0.0
            self.interval = self.cfg.base_interval
            self._save_state()
            self.log.warning("人工 reset: 状态恢复 NORMAL")
            return self._status_locked()

    def _status_locked(self):
        now = time.monotonic()
        return {"state": self.state,
                "cooldown_remain_sec": round(max(0.0, self.cooldown_until - now), 1),
                "strikes": self.strikes,
                "success_run": self.success_run,
                "interval": self.interval,
                "burst_count": self.burst_count,
                "version": VERSION}

    def status(self):
        self.check_state()
        with self.lock:
            return self._status_locked()

    def note_host_hit(self, host):
        # 非白名单域名单分钟 >10 次告警 (疑似新镜像漏限速)
        now = time.monotonic()
        with self.lock:
            hits = [t for t in self.host_hits.get(host, []) if now - t < 60]
            hits.append(now)
            self.host_hits[host] = hits
            if len(hits) == 11:
                self.log.warning("非白名单域名高频告警: %s 单分钟 %d 次请求 (疑似 JavDB 新镜像漏限速, 请核查)", host, len(hits))
                return True
        return False

    # -- 核心: 调用方在发 JavDB 请求前调用, 返回实际等待的秒数 -----------
    def wait_before(self, host):
        """在发起 JavDB 请求前等待。返回等待秒数。非 JavDB 不调用本方法。

        v1.0.4: 锁内只预约槽位, 睡眠在锁外。多个请求可并行睡眠。
        """
        # 1) 锁内预约槽位 (快, 不睡眠): 算出本请求可以开始的时间。
        with self.lock:
            now = time.monotonic()

            # 分批减速 (v1.0.3 起): 每 burst_limit 个请求后进入慢速模式,
            # 间隔升到 slow_interval, 持续 burst_limit 个请求后恢复。
            # 平均速率仍很保守: 30 个 @5s + 30 个 @8s = 60 个 / 390 秒
            # ≈ 每 6.5 秒一个, 远低于 JavDB 的风控阈值。
            # 每 burst_limit(35) 次插入一次 45~75s 休眠, 打断连续请求窗口。
            rest = 0.0
            if self.pending_rest:
                rest = self.pending_rest
                self.pending_rest = 0.0
                self.slow_until = now + rest
                self.state = "SLOW" if self.state == "NORMAL" else self.state
                self.log.info("JavDB 已连续请求 %d 个, 插入休眠 %.0fs 防风控", self.cfg.burst_limit, rest)
            base = 10.0 if self.state == "HALF_OPEN" else self.interval
            spacing = self._jittered(base) / self.concurrency
            slot = max(now, self.cooldown_until, self.next_slot) + rest
            self.next_slot = slot + spacing
            self.burst_count += 1
            if self.burst_count >= self.cfg.burst_limit:
                self.burst_count = 0
                self.pending_rest = random.uniform(45.0, 75.0)

        # 2) 锁外睡眠到槽位时间。睡眠中每 0.5 秒复查一次冷却: 如果睡眠
        #    期间有请求触发了 429/403/503, 冷却截止时间会延后, 本请求
        #    也要跟着等, 不能按原槽位提前冲出去。
        t_start = time.monotonic()
        while True:
            with self.lock:
                target = max(slot, self.cooldown_until)
            now = time.monotonic()
            if target <= now:
                break
            time.sleep(min(target - now, 0.5))
        return max(0.0, time.monotonic() - t_start)

    # -- 调用方在拿到 JavDB 响应后调用, 更新间隔与计数 ---------------------
    def note_result(self, status):
        """status: HTTP 状态码 (int)。CONNECT 隧道拿不到状态码时传 None。
        明文 HTTP 的 429/503/403 走 rate_limit 退避, 2xx/3xx 走 ok。"""
        if status is None:
            return
        if status in (429, 403, 503):
            self.signal("rate_limit", status=status)
        elif 200 <= status < 400:
            # 明文成功也计入恢复计数 (含 NORMAL 下的连续成功清零 strikes)
            with self.lock:
                if self.state == "NORMAL" and self.strikes:
                    self.success_run += 1
                    if self.success_run >= self.cfg.success_reset:
                        self.strikes = 0
                        self.success_run = 0
                        self._save_state()
                        return
                    return
            self.signal("ok", status=status)

# ---------------------------------------------------------------------------
# 响应缓存 (v1.0.4: 仅限明文 HTTP GET, 仅限 JavDB)
# ---------------------------------------------------------------------------
# 重要限制: AVdb 访问 JavDB 用的是 HTTPS, 走 CONNECT 隧道, 代理只能
# 看到主机名, 看不到路径和响应内容, 所以 CONNECT 流量无法缓存。
# 本缓存只对明文 HTTP GET 请求生效 (例如 JavDB 图片/资源走 HTTP 的
# 情况, 以及将来翻译层走 HTTP 的场景)。要缓存 HTTPS 需要 MITM 解密,
# 得给 AVdb 装自签 CA, 不在 v1.0.4 范围内, 不要悄悄做。
#
# 缓存的意义:
# - 重复的明文 HTTP 请求直接返回, 不占限速槽位, 不再去 JavDB。
# - 为将来 C 路 (本地缓存桥) 打基础: 缓存先长在代理里。
# HTTPS API 的提速主要靠并发 + 槽位预约, 不是靠这个缓存。
# 缓存键是 URL 的 SHA-256 (不存明文 URL, 避免查询串里的敏感参数落盘;
# 本缓存只在内存里, 进程重启即清空, 不写文件)。

class ResponseCache:
    def __init__(self, cfg, log):
        self.cfg = cfg
        self.log = log
        self.lock = threading.Lock()
        self.ttl = float(getattr(cfg, "cache_ttl", 21600.0))
        self.max_entries = int(getattr(cfg, "cache_max_entries", 500))
        self.store = {}   # key -> (expires_at, status, headers, body)
        self.order = []   # FIFO 顺序, 用于淘汰最旧的

    def _key(self, url):
        return hashlib.sha256(url.encode("utf-8")).hexdigest()

    def get(self, url):
        """命中返回 (status, headers, body), 未命中/过期返回 None。"""
        if self.ttl <= 0:
            return None
        k = self._key(url)
        with self.lock:
            ent = self.store.get(k)
            if not ent:
                return None
            expires_at, status, headers, body = ent
            if time.monotonic() >= expires_at:
                del self.store[k]
                try:
                    self.order.remove(k)
                except ValueError:
                    pass
                return None
            return (status, headers, body)

    def put(self, url, status, headers, body):
        """只缓存 200 的响应。headers 是 [(k, v), ...] 列表, 原样存起来
        (不用 dict, 避免丢掉重复头, 比如多个 Set-Cookie)。"""
        if self.ttl <= 0 or status != 200:
            return
        k = self._key(url)
        with self.lock:
            if k not in self.store and len(self.store) >= self.max_entries:
                old = self.order.pop(0)
                self.store.pop(old, None)
            if k not in self.store:
                self.order.append(k)
            self.store[k] = (time.monotonic() + self.ttl * random.uniform(0.8, 1.2), status,
                             list(headers), bytes(body))


# ---------------------------------------------------------------------------
# 代理处理器
# ---------------------------------------------------------------------------

_HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade", "proxy-connection",
}


class ProxyHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "JavDBAntiBanProxy/" + VERSION
    limiter = None   # 由 main() 注入
    log = None       # 由 main() 注入
    cache = None     # v1.0.4: 由 main() 注入, 明文 HTTP GET 缓存
    jsonl = None     # v1.1.0: JSONL 效果度量日志
    cfg = None

    def _jsonl(self, host, method, status, wait_ms, upstream_ms, bytes_rx, cache_hit):
        if self.jsonl is None:
            return
        try:
            state, _ = self.limiter.check_state()
            self.jsonl.info(json.dumps({
                "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "host": host, "method": method, "status": status,
                "wait_ms": int(wait_ms), "upstream_ms": int(upstream_ms),
                "bytes_rx": int(bytes_rx), "cache_hit": bool(cache_hit),
                "state": state}, ensure_ascii=False))
        except Exception:
            pass

    def _is_local_client(self):
        try:
            ip = ipaddress.ip_address(self.client_address[0])
        except ValueError:
            return False
        nets = ["127.0.0.0/8", "192.168.0.0/16", "172.16.0.0/12", "10.0.0.0/8"]
        return any(ip in ipaddress.ip_network(n) for n in nets)

    def _send_json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle_antiban_api(self):
        if not self._is_local_client():
            self.send_error(403, "Forbidden")
            return
        path = urllib.parse.urlsplit(self.path).path
        if path == "/_antiban/status" and self.command == "GET":
            self._send_json(200, self.limiter.status())
            return
        if path == "/_antiban/reset" and self.command == "POST":
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            self._send_json(200, self.limiter.reset())
            return
        if path == "/_antiban/signal" and self.command == "POST":
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            try:
                data = json.loads(raw.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                self._send_json(400, {"error": "invalid json"})
                return
            reason = str(data.get("reason") or "")
            if reason not in ("rate_limit", "geo_block", "auth_error", "ok"):
                self._send_json(400, {"error": "invalid reason", "allowed": ["rate_limit", "geo_block", "auth_error", "ok"]})
                return
            st = self.limiter.signal(reason, status=data.get("status"),
                                     retry_after=data.get("retry_after") or 0)
            self._jsonl(str(data.get("host") or ""), "SIGNAL", data.get("status"), 0, 0, 0, False)
            self._send_json(200, st)
            return
        self._send_json(404, {"error": "not found"})

    def _fail_fast(self):
        # 返回 True 表示已快速失败, 调用方应直接 return。
        state, remain = self.limiter.check_state()
        if state == "HALTED":
            body = b"Antiban Halted"
            self.send_response(503, "Antiban Halted")
            self.send_header("X-Antiban-State", "HALTED")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass
            return True
        if state == "COOLDOWN":
            if remain <= 15:
                time.sleep(remain)
                return False
            body = b"Antiban Cooldown"
            self.send_response(503, "Antiban Cooldown")
            self.send_header("Retry-After", str(int(remain) + 1))
            self.send_header("X-Antiban-State", "COOLDOWN")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass
            return True
        return False

    def _connect_upstream(self, host, port):
        # 串联上游 mihomo: 先连 127.0.0.1:7890, 再发 CONNECT 隧道请求。
        up = socket.create_connection(
            (self.cfg.upstream_host, self.cfg.upstream_port), timeout=30)
        req = ("CONNECT %s:%d HTTP/1.1\r\nHost: %s:%d\r\n"
               "Proxy-Connection: keep-alive\r\n\r\n" % (host, port, host, port))
        up.sendall(req.encode("ascii", "ignore"))
        buf = b""
        while b"\r\n\r\n" not in buf and len(buf) < 65536:
            chunk = up.recv(4096)
            if not chunk:
                break
            buf += chunk
        head = buf.split(b"\r\n", 1)[0].decode("latin1", "ignore")
        parts = head.split()
        code = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        if code != 200:
            up.close()
            raise OSError("upstream CONNECT %s:%d -> %s" % (host, port, head))
        return up

    # -- 日志只写到文件/标准输出, 不走默认的 stderr 格式 ------------------
    def log_message(self, fmt, *args):
        if self.log is not None:
            self.log.info("%s - %s", self.address_string(), fmt % args)

    # -- 工具 ---------------------------------------------------------------
    def _safe_log_url(self, url):
        """只记 host + path, 不记查询串 (查询串可能含敏感参数)。"""
        try:
            p = urllib.parse.urlsplit(url)
            return (p.netloc or "") + (p.path or "/")
        except ValueError:
            return url[:120]

    # -- CONNECT: HTTPS 隧道 (JavDB 主要是这条路) --------------------------
    def do_CONNECT(self):
        hostport = self.path  # 形如 example.com:443
        host = hostport.split(":")[0]
        port = 443
        if ":" in hostport:
            try:
                port = int(hostport.rsplit(":", 1)[1])
            except ValueError:
                port = 443
        javdb = is_javdb_host(host)

        if not javdb:
            self.limiter.note_host_hit(host)
        waited = 0.0
        if javdb:
            if self._fail_fast():
                self._jsonl(host, "CONNECT", 503, 0, 0, 0, False)
                return
            waited = self.limiter.wait_before(host)

        t_up = time.monotonic()
        try:
            upstream = self._connect_upstream(host, port)
        except OSError as e:
            self.log.warning("CONNECT %s 失败: %s (等待了 %.1fs)", hostport, e, waited)
            self.send_error(502, "Bad Gateway")
            return

        # 隧道已建立。JavDB 的 TLS 内容加密, 代理看不到路径和状态码,
        # 所以这里无法按状态码退避, 全靠事前限速 + 分批休息来防风控。
        self.send_response(200, "Connection Established")
        self.send_header("Proxy-Agent", self.server_version)
        self.end_headers()
        # 记录每一次 JavDB CONNECT (不管等了多久), 这样日志是可靠的
        # 到达证明; 不记录就无法判断请求到底有没有走到代理。
        upstream_ms = (time.monotonic() - t_up) * 1000.0
        if javdb:
            self.log.info("CONNECT %s 已建立 (JavDB, 等待 %.1fs, 上游 %.0fms)", hostport, waited, upstream_ms)
        bytes_rx = self._relay(self.connection, upstream)
        if javdb:
            self._jsonl(host, "CONNECT", 200, waited * 1000, upstream_ms, bytes_rx, False)

    def _relay(self, client_sock, upstream_sock):
        """双向转发隧道数据, 直到一端关闭。返回上游->客户端字节数。"""
        bytes_rx = 0
        socks = [client_sock, upstream_sock]
        try:
            while True:
                r, _, _ = select.select(socks, [], [], 60)
                if not r:
                    break
                for s in r:
                    try:
                        data = s.recv(65536)
                    except OSError:
                        return bytes_rx
                    if not data:
                        return bytes_rx
                    if s is upstream_sock:
                        bytes_rx += len(data)
                    other = upstream_sock if s is client_sock else client_sock
                    try:
                        other.sendall(data)
                    except OSError:
                        return bytes_rx
        finally:
            for s in socks:
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    s.close()
                except OSError:
                    pass
        return bytes_rx

    def _send_cached(self, status, headers, body):
        """回写缓存命中的响应 (v1.0.4)。"""
        self.send_response(status)
        for k, v in headers:
            if k.lower() in _HOP_BY_HOP or k.lower() == "content-length":
                continue
            try:
                self.send_header(k, v)
            except ValueError:
                continue
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    # -- 普通 HTTP 请求 (GET/POST/HEAD/PUT/DELETE 等) -----------------------
    def _handle_http(self):
        if self.path.startswith("/_antiban/"):
            self._handle_antiban_api()
            return
        url = self.path
        parsed = urllib.parse.urlsplit(url)
        if parsed.netloc:
            host = parsed.netloc
            path = parsed.path or "/"
            if parsed.query:
                path += "?" + parsed.query
            use_https = parsed.scheme == "https"
            cache_url = url
        else:
            host = self.headers.get("Host", "")
            path = url
            use_https = False
            cache_url = "http://" + host + path
        hostname = host.split(":")[0]
        javdb = is_javdb_host(hostname)

        # v1.0.4: 明文 HTTP GET 先查缓存, 命中直接返回, 不占限速槽位,
        # 也不去 JavDB。HTTPS (CONNECT 隧道) 不走这里, 无法缓存。
        if javdb and self.command == "GET" and self.cache is not None:
            hit = self.cache.get(cache_url)
            if hit is not None:
                status, headers, body = hit
                self.log.info("JavDB 缓存命中 %s -> %d (不占限速槽位, 直接返回)",
                              self._safe_log_url(cache_url), status)
                self._send_cached(status, headers, body)
                self._jsonl(hostname, self.command, status, 0, 0, len(body), True)
                return

        if not javdb:
            self.limiter.note_host_hit(hostname)
        waited = 0.0
        if javdb:
            if self._fail_fast():
                self._jsonl(hostname, self.command, 503, 0, 0, 0, False)
                return
            waited = self.limiter.wait_before(hostname)

        # 读请求体
        length = 0
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        body = self.rfile.read(length) if length > 0 else None

        # 转发请求头 (去掉 hop-by-hop 头)
        fwd = {}
        for k, v in self.headers.items():
            if k.lower() in _HOP_BY_HOP:
                continue
            fwd[k] = v
        fwd["Host"] = host

        t0 = time.monotonic()
        try:
            # 串联上游 mihomo: 以绝对 URI 形式把请求交给上游代理,
            # 由 mihomo 按规则选出口 (JavDB->新加坡专线, 刮削->日本, LAN->DIRECT)。
            abs_url = url if parsed.netloc else ("http://" + host + path)
            conn = http.client.HTTPConnection(
                self.cfg.upstream_host, self.cfg.upstream_port, timeout=30)
            conn.request(self.command, abs_url, body=body, headers=fwd)
            resp = conn.getresponse()
            resp_body = resp.read()
            status = resp.status
            ms = (time.monotonic() - t0) * 1000.0
        except (OSError, http.client.HTTPException) as e:
            self.log.warning("转发 %s 失败: %s (等待了 %.1fs)",
                             self._safe_log_url(url), e, waited)
            self.send_error(502, "Bad Gateway")
            return

        if javdb:
            self.limiter.note_result(status)
            # v1.0.4: 明文 HTTP GET 的 200 响应存入缓存 (ResponseCache.put
            # 内部会检查状态码, 非 200 不存)。HTTPS 不走这里。
            if self.command == "GET" and self.cache is not None:
                self.cache.put(cache_url, status, resp.getheaders(), resp_body)
            self.log.info("JavDB %s %s -> %d (等待 %.1fs, 耗时 %.0fms)",
                          self.command, self._safe_log_url(url), status, waited, ms)
            if ms > self.limiter.cfg.slow_ms:
                self.log.info("JavDB 响应变慢 (%.0fms), 保持当前间隔不加速", ms)
            self._jsonl(hostname, self.command, status, waited * 1000, ms, len(resp_body), False)

        # 回写响应
        self.send_response(status, resp.reason)
        for k, v in resp.getheaders():
            if k.lower() in _HOP_BY_HOP or k.lower() == "content-length":
                continue
            try:
                self.send_header(k, v)
            except ValueError:
                continue
        self.send_header("Content-Length", str(len(resp_body)))
        self.end_headers()
        if resp_body:
            self.wfile.write(resp_body)
        try:
            conn.close()
        except OSError:
            pass

    do_GET = _handle_http
    do_POST = _handle_http
    do_HEAD = _handle_http
    do_PUT = _handle_http
    do_DELETE = _handle_http
    do_PATCH = _handle_http
    do_OPTIONS = _handle_http


class ThreadingProxyServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

def build_jsonl_logger(log_file):
    # JSONL 效果度量日志: 与文本日志同目录, 每日轮转保留 30 天。
    logger = logging.getLogger("javdb-antiban-jsonl")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if log_file:
        path = log_file[:-4] + ".jsonl" if log_file.endswith(".log") else log_file + ".jsonl"
        try:
            d = os.path.dirname(path)
            if d:
                os.makedirs(d, exist_ok=True)
            fh = logging.handlers.TimedRotatingFileHandler(
                path, when="midnight", backupCount=30, encoding="utf-8")
            fh.setFormatter(logging.Formatter("%(message)s"))
            logger.addHandler(fh)
        except OSError:
            pass
    return logger


def build_logger(log_file):
    logger = logging.getLogger("javdb-antiban-proxy")
    logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s",
                            datefmt="%Y-%m-%d %H:%M:%S")
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    logger.addHandler(sh)
    if log_file:
        try:
            d = os.path.dirname(log_file)
            if d:
                os.makedirs(d, exist_ok=True)
            fh = logging.FileHandler(log_file, encoding="utf-8")
            fh.setFormatter(fmt)
            logger.addHandler(fh)
        except OSError as e:
            logger.warning("日志文件 %s 打不开 (%s), 只输出到标准输出", log_file, e)
    return logger


def main():
    ap = argparse.ArgumentParser(
        description="JavDB 防风控限速代理: 只限速 JavDB, 其他站点直通。")
    ap.add_argument("--host", default=None, help="监听地址 (默认 127.0.0.1)")
    ap.add_argument("--port", type=int, default=None, help="监听端口 (默认 18080)")
    ap.add_argument("--log", default=None, help="日志文件路径")
    ap.add_argument("--state", default=None, help="状态文件路径 (保存间隔/触发次数)")
    ap.add_argument("--test-javdb", action="store_true",
                    help="启动后向 javdb.com 发一次探测请求并退出 (仅用于测试连通性)")
    args = ap.parse_args()

    cfg = Config(args)
    log = build_logger(cfg.log_file)
    # v1.0.3: 启动时确保状态文件目录存在 (v1.0.2 部署后发现
    # /var/lib/javdb-antiban-proxy/ 从未创建, 状态文件无法保存)。
    try:
        d = os.path.dirname(cfg.state_file)
        if d:
            os.makedirs(d, exist_ok=True)
    except OSError:
        pass
    limiter = RateLimiter(cfg, log)
    cache = ResponseCache(cfg, log)

    ProxyHandler.limiter = limiter
    ProxyHandler.log = log
    ProxyHandler.cache = cache
    ProxyHandler.jsonl = build_jsonl_logger(cfg.log_file)
    ProxyHandler.cfg = cfg

    log.info("JavDB 防风控代理 v%s 启动", VERSION)
    log.info("监听 %s:%d | 基础间隔 %.1fs (抖动 ±%d%%) | 并发 %d | 分批 %d 个后减速到 %.1fs | "
             "缓存 TTL %.0f 小时 (仅明文 HTTP) | 遇 429/403/503 指数退避, 冷却上限 %.0fs",
             cfg.host, cfg.port, cfg.base_interval, int(cfg.jitter * 100),
             cfg.concurrency, cfg.burst_limit, cfg.slow_interval,
             cfg.cache_ttl / 3600.0, cfg.cooldown_max)
    log.info("只限速 JavDB 请求 (镜像域名正则匹配), 其余直通; 全部流量串联上游 mihomo %s:%d; 信号接口 /_antiban/signal|status|reset (仅局域网)", cfg.upstream_host, cfg.upstream_port)

    server = ThreadingProxyServer((cfg.host, cfg.port), ProxyHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        log.info("代理已停止")
        server.server_close()


if __name__ == "__main__":
    main()
