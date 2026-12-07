# 跨系统追踪契约（trace-contract v1）

> 适用：Matrix（治理）、box（证据）、world-model（结构）
> 目标：**一次任务在三套系统里的记录能按同一个 `trace_id` 串起来**。
> 状态：v1 已实现（2026-12-04）

## 1. 请求头（唯一契约）

| 头 | 必填 | 含义 | 示例 |
|---|---|---|---|
| `X-Caller-ID` | 是 | 谁授权（人/服务） | `trine` |
| `X-Agent-Framework` | 建议 | 执行框架 | `codex` / `claude-code` / `script` |
| `X-Agent-Model` | 建议 | 模型 | `gpt-5-codex` / `deepseek-flash` |
| `X-Trace-ID` | 建议 | 跨系统追踪 id；缺失时由第一个收到的系统生成 | `trace-7f3a…` |

- 三元组 `caller/framework/model` 合成 `agent_id`，用于审计聚合。
- **兼容别名**：`X-Framework` / `X-Model` 仍然接受（Matrix 旧调用方）。
- **只做归属，不做鉴权**：header 不会改变 token/API key 的鉴权结果。

## 2. 各系统落在哪

| 系统 | 存储位置 | 字段 |
|---|---|---|
| **Matrix** | `admin_access_log` | `trace_id` + `caller_id` + `framework` + `model` |
| **box** | `box_items.source_ref` / `box_items.stored_by` / `trace.jsonl` 的 args | `trace_id`、`agent_id`、`stored_by` |
| **world-model** | `graph_ops` | `caller_id`（= agent_id）、`trace_id`、`meta.principal` |

三套系统都会在响应里**回写 `X-Trace-ID`**，缺失时生成。

## 3. 事件命名

跨系统不强制统一事件结构，只约定 **`op` 前缀**：

```
matrix.enter_room / matrix.submit_artifact / matrix.finish_node
box.store / box.replace / box.append_event / box.consume
wm.register / wm.add_node / wm.add_edge / wm.reason
```

每条记录保留原始字段；需要合并时按 `trace_id` 关联即可。

## 4. 传递示例

```bash
TRACE=trace-$(openssl rand -hex 8)

# 1) Matrix 派活
curl -X POST $MATRIX/api/plugin/enter-room \
  -H "X-Caller-ID: trine" -H "X-Agent-Framework: codex" \
  -H "X-Agent-Model: gpt-5-codex" -H "X-Trace-ID: $TRACE"

# 2) 产物落 box（同一个 trace）
curl -X POST $BOX/mcp \
  -H "Authorization: Bearer $BOX_TOKEN" \
  -H "X-Caller-ID: trine" -H "X-Agent-Framework: codex" \
  -H "X-Agent-Model: gpt-5-codex" -H "X-Trace-ID: $TRACE"

# 3) 结构写入 wm
curl -X POST $WM/api/v1/world/register \
  -H "Authorization: Bearer $WM_KEY" \
  -H "X-Caller-ID: trine" -H "X-Agent-Framework: codex" \
  -H "X-Agent-Model: gpt-5-codex" -H "X-Trace-ID: $TRACE"
```

## 5. 查询

| 系统 | 查询方式 |
|---|---|
| Matrix | `admin_access_log WHERE trace_id = $1`（或审计 API） |
| box | `box_list_events` 的 args.trace_id；`box_browse` 按 `source_ref` 过滤 |
| wm | `GET /api/v1/world/:domain/events?caller_id=…`（trace_id 在条目里） |

**合并查询**（推荐）：

```bash
BOX_TOKEN=… WM_KEY=… MATRIX_AUDIT_JSON=/tmp/audit.json \
  python3 scripts/trace_merge.py --trace-id trace-e2e-001
# 输出: time | system | op | actor | detail
```

Matrix 目前没有公开的审计查询 API；用 `psql` 导出 `admin_access_log`
为 JSON（字段含 `trace_id/caller_id/framework/model/method/path/created_at`）
后通过 `MATRIX_AUDIT_JSON` 传入。

## 6. 已知边界

- wm 的 `trace_id` 目前只落在 **graph_ops**（图写入）。只读查询不产生记录。
- box 的 `trace_id` 落在写路径（store/replace/append_event）；下载/消费记录在 `consumes` 里，暂未带 trace。
- Matrix 的 `trace_id` 目前覆盖 **admin 端点**；plugin 端点（enter/contract/submit/finish）的 trace 透传是下一步。
- 三套系统的 `trace_id` 都是**字符串**，不做格式校验（UUID/自定义都可以）。
