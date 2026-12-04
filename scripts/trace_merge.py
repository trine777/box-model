#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""trace_merge.py — 按 trace_id 合并 matrix / box / wm 的时间线

一次任务会同时落在三套系统里（见 docs/trace-contract.md）。本脚本输入一个
trace_id，分别查询三套系统，按时间排序输出一条统一时间线。

用法:
  python3 scripts/trace_merge.py --trace-id trace-e2e-001
  python3 scripts/trace_merge.py --trace-id trace-e2e-001 --json
  python3 scripts/trace_merge.py --trace-id t --domain arch-toolchain

环境变量:
  BOX_ENDPOINT (默认 http://127.0.0.1:7777)   BOX_TOKEN
  WM_URL       (默认 http://127.0.0.1:3001)   WM_KEY
  MATRIX_AUDIT_JSON  (可选) matrix admin_access_log 的 JSON 导出路径；
                     matrix 目前没有公开的审计查询 API，没有这个文件就跳过。

输出列: time | system | op | actor | detail
"""
import argparse
import json
import os
import sys
import urllib.request
from datetime import datetime, timezone

BOX_EP = os.environ.get("BOX_ENDPOINT", "http://127.0.0.1:7777").rstrip("/")
BOX_TOK = os.environ.get("BOX_TOKEN", "")
WM_URL = os.environ.get("WM_URL", "http://127.0.0.1:3001").rstrip("/")
WM_KEY = os.environ.get("WM_KEY", os.environ.get("API_KEY", ""))
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ---------- 通用 HTTP ----------

def http_json(method, url, body=None, headers=None):
    h = {"Content-Type": "application/json", "Accept": "application/json"}
    h.update(headers or {})
    req = urllib.request.Request(url, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers=h)
    with _opener.open(req, timeout=30) as r:
        raw = r.read().decode()
    return json.loads(raw) if raw.strip() else {}


# ---------- box: 最小 MCP 客户端 ----------

class BoxClient:
    def __init__(self):
        self.sid = None
        self.seq = 0

    def _rpc(self, method, params, notify=False):
        self.seq += 1
        body = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            body["id"] = self.seq
        h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if BOX_TOK:
            h["Authorization"] = "Bearer " + BOX_TOK
        if self.sid:
            h["Mcp-Session-Id"] = self.sid
        req = urllib.request.Request(BOX_EP + "/mcp", data=json.dumps(body).encode(),
                                     headers=h, method="POST")
        with _opener.open(req, timeout=30) as r:
            self.sid = r.headers.get("Mcp-Session-Id") or self.sid
            raw = r.read().decode()
        if notify:
            return {}
        for line in raw.splitlines():
            if line.startswith("data: "):
                return json.loads(line[6:])
        return json.loads(raw) if raw.strip() else {}

    def init(self):
        self._rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                 "clientInfo": {"name": "trace-merge", "version": "1"}})
        self._rpc("notifications/initialized", {}, notify=True)

    def call(self, tool, args):
        r = self._rpc("tools/call", {"name": tool, "arguments": args})
        res = (r or {}).get("result", {})
        if res.get("isError"):
            txt = (res.get("content") or [{}])[0].get("text", "box error")
            raise RuntimeError(txt)
        txt = (res.get("content") or [{}])[0].get("text", "{}")
        return json.loads(txt) if txt.strip() else {}


# ---------- 三系统采集 ----------

def collect_wm(trace_id, domain=None):
    headers = {"Authorization": "Bearer " + WM_KEY} if WM_KEY else {}
    domains = [domain] if domain else [w["domain"] for w in
                                       http_json("GET", WM_URL + "/api/v1/world", headers=headers).get("worlds", [])]
    out = []
    for d in domains:
        try:
            data = http_json("GET", f"{WM_URL}/api/v1/world/{d}/events?limit=1000", headers=headers)
        except Exception as e:
            print(f"[wm] {d}: {e}", file=sys.stderr)
            continue
        for e in data.get("entries", []):
            if e.get("trace_id") != trace_id:
                continue
            out.append({
                "ts": e.get("ts"),
                "system": "wm",
                "op": "wm." + str(e.get("operation", "")),
                "actor": e.get("caller_id") or "",
                "detail": e.get("target_id") or "",
                "domain": d,
            })
    return out


def collect_box(trace_id):
    if not BOX_TOK:
        print("[box] no BOX_TOKEN; skipped", file=sys.stderr)
        return []
    box = BoxClient()
    box.init()
    out = []
    try:
        globes = box.call("box_globes", {})
    except Exception as e:
        print(f"[box] globes failed: {e}", file=sys.stderr)
        return []
    for g in globes.get("globes", []):
        for b in g.get("boxes", []):
            bid = b.get("id")
            if not bid:
                continue
            try:
                items = box.call("box_browse", {"box_id": bid, "source_ref": {"trace_id": trace_id}, "limit": 200})
            except Exception:
                continue
            for it in items.get("items", []):
                ts = it.get("stored_at")
                out.append({
                    "ts": _parse_ts(ts),
                    "system": "box",
                    "op": "box.store",
                    "actor": it.get("stored_by") or "",
                    "detail": f"{it.get('id')} {it.get('kind')}",
                })
                try:
                    ev = box.call("box_list_events", {"item_id": it.get("id")})
                except Exception:
                    continue
                for step in ev.get("events", []):
                    args = _maybe_json(step.get("args"))
                    if not isinstance(args, dict) or args.get("trace_id") != trace_id:
                        continue
                    out.append({
                        "ts": _parse_ts(step.get("appended_at")) or 0,
                        "system": "box",
                        "op": "box." + str(step.get("op", "")),
                        "actor": args.get("agent_id") or args.get("caller_id") or "",
                        "detail": f"step={step.get('step')}",
                    })
    return out


def collect_matrix(trace_id):
    path = os.environ.get("MATRIX_AUDIT_JSON")
    if not path or not os.path.exists(path):
        print("[matrix] skipped (set MATRIX_AUDIT_JSON=<admin_access_log export>)", file=sys.stderr)
        return []
    rows = json.load(open(path, encoding="utf-8"))
    out = []
    for r in rows:
        if r.get("trace_id") != trace_id:
            continue
        out.append({
            "ts": _parse_ts(r.get("created_at")),
            "system": "matrix",
            "op": "matrix." + str(r.get("method", "")).lower() + " " + str(r.get("path", "")),
            "actor": r.get("caller_id") or "",
            "detail": f"status={r.get('status_code')} ok={r.get('auth_ok')}",
        })
    return out


# ---------- 工具 ----------

def _parse_ts(v):
    if not v:
        return 0
    if isinstance(v, (int, float)):
        return int(v)
    try:
        return int(datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp() * 1000)
    except Exception:
        return 0


def _maybe_json(v):
    if isinstance(v, dict):
        return v
    if isinstance(v, str) and v.strip().startswith("{"):
        try:
            return json.loads(v)
        except Exception:
            return None
    return None


def fmt_ts(ms):
    if not ms:
        return "-"
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--trace-id", required=True)
    ap.add_argument("--domain", help="只查某个 wm 世界")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    rows = []
    rows += collect_wm(args.trace_id, args.domain)
    rows += collect_box(args.trace_id)
    rows += collect_matrix(args.trace_id)
    rows.sort(key=lambda r: r["ts"] or 0)

    if args.json:
        print(json.dumps({"trace_id": args.trace_id, "events": rows}, ensure_ascii=False, indent=2))
        return

    print(f"trace: {args.trace_id}  ({len(rows)} events)")
    print("-" * 100)
    for r in rows:
        print(f"{fmt_ts(r['ts'])}  {r['system']:6}  {r['op']:38}  {r['actor']:28}  {r['detail']}")
    if not rows:
        print("(no events — 检查 trace_id、token、以及调用方是否带 X-Trace-ID)")


if __name__ == "__main__":
    main()
