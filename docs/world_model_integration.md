# World Model × Box 集成契约

> 状态：R17 · 本地部署（`:7777`）+ wm（`:3001`）
> 定位：**wm 管"应该有什么、缺什么"，box 管"东西在哪、谁用过、哪一步产的"**。

## 1. 分工边界（不要越界）

| | wm（World Kernel） | box（符径） |
|---|---|---|
| 权威数据 | World Graph（节点/边），SQLite `data/windborne.db` | 物理产物 + 路径账本，`~/.box/` |
| 强项 | 结构建模、约束检查、缺口推理、意图 | 寻址（7 种 URI）、sha256 去重、版本链、消费审计、交付 |
| 明确不做 | 不存字节、不 de-dup、不记消费 | 不做语义检索、不做图推理、不跑事务 |
| SoR 关系 | 图的 SoR | 物理与事件的 SoR |

**只做单向引用，不做双向同步。** 两边用 id 互指，不复制事实。

## 2. URI 契约：`box://<box_key>/<item_id>`

wm 的 `ArtifactNode.content_ref` 从自由字符串升级为可解析引用：

```
box://km-wm-artifacts/item_3f2a...
```

规则：

- `box_key` 是 box 的 key（kebab-case，带 sphere 前缀，见 `docs/naming.md`）
- `item_id` 是 `box_store` 返回的 `item.id`（`item_` 前缀）
- 旧数据保持 `ref://<domain>/<id>` 不变，读取方两种都要能处理
- 解析失败不得抛错，降级为"仅元数据，无物理内容"

## 3. 写入流程（wm 产出物 → box）

```ts
// 1) 上传字节：box 负责 hash + 去重，返回 storage_uri
const { sha256, size, storage_uri } = await fetch(`${BOX}/blob/upload`, {
  method: "POST",
  body: bytes,
  headers: { "content-type": "application/pdf" },
}).then((r) => r.json());

// 2) 登记 item：idem_key 保证同一产物重跑不重复
const item = await boxMcp.callTool("box_store", {
  box_id,
  idem_key: `${domain}:${nodeId}:v1`,
  kind: "artifact",
  storage_uri,
  format: "pdf",
  source_ref: { domain, node_id: nodeId, iface: "world-model" },
  symbols: [
    { kind: "kind", value: "X" },              // External
    { kind: "domain", value: "wm:digital_infrastructure" },
  ],
});

// 3) wm 侧只存指针
await wm.addNode({
  type: "artifact",
  artifact_type: "report",
  content_ref: `box://km-wm-artifacts/${item.id}`,
  produced_by: flowId,
  eval_metrics: {},
});
```

约束：

- **不要把字节塞进 wm 节点**。wm 的 `content_ref` 永远是 URI。
- **idem_key 必带 domain + node_id**，否则同一逻辑产物会重复登记。
- 更新产物一律 `box_replace_item`（新版本），不要覆盖旧 item。

### 3.1 自动化（R17.1，已实现）

`POST /api/v1/world/register` 的 artifact item 可以直接带内容，wm 自动落 box，调用方不用先手动上传：

| 字段 | 含义 |
|---|---|
| `content` | 内联文本（JSON / markdown / 任意字符串） |
| `content_base64` | 内联二进制 |
| `content_ref` | `file://<path>` 或绝对路径，wm 读文件后上传 |
| `format` | `json` / `markdown` / `text` / `bin` |

响应新增 `box_stored: [{item_id, node_id, content_ref, deduped}]`。

- **失败不阻断注册**：box 不可用时 `content_ref` 退回 `ref://<domain>/<id>`，原因写入 `warnings`
- `BOX_SINK=0` 整体关闭；`BOX_BOX_KEY` 指定目标 box（默认 `km-wm-artifacts`）
- `idem_key = wm:<domain>:<node_id>:<sha256 前 16 位>` —— 同一内容重复注册返回同一 item
- 目标 box 的 owner 必须等于 box-mcp 的 `--owner`，否则 `forbidden: caller_owner_mismatch`

## 4. 读取流程

```
content_ref = box://km-wm-artifacts/item_xxx
        │
        ├─ 有本地 box（:7777）→ GET /items/item_xxx/blob   （流式，支持 Range）
        └─ 无 box / 离线       → 降级：只用 wm 节点的元数据
```

`GET /items/<id>/blob` 是"只拿 id 也能下载"的路径，不需要知道 box_id。

## 5. 过程账本（L2，已实现）

一次 wm 体检 = 一条 box 程辙：

```
box_task_start                      → 拿 token
box_append_event(op=reasoning)      → 记 gaps / composition / evolution / emergent 摘要
box_task_finish(status=✓)           → 画 ✓ 游标
```

`POST /api/v1/world/:domain/reasoning/run` 的响应新增：

```json
{ "report": {...},
  "trace": { "task_id": "item_…", "token": "tsk_…",
             "content_ref": "box://ops-wm-traces/item_…", "events": 1 } }
```

实现约定：

- `BOX_TRACE=0` 关闭；`BOX_TRACE_BOX_KEY` 指定目标 box（默认 `ops-wm-traces`）
- box 不可用 → 只加 `warnings`，report 照常返回（**永不阻断推理**）
- box 重启会清空进程内 session（不变式 #11），客户端自动重新握手重试一次
- 只记「这次推理发生过 + 产出摘要」，图的 SoR 仍是 wm 的 SQLite

之后任何事件都能翻转游标（`✓ → →`），因为它是 append-only 账本，不是事务。
关键：**wm 的 sqlite 仍是图的 SoR**，box 只记"这次推理发生过 + 用了哪些 node id"。

## 6. 本地部署

| 服务 | 地址 | 认证 |
|---|---|---|
| box-mcp | `http://127.0.0.1:7777/mcp` | tailnet 内免 token（`--trust-tailnet`） |
| wm | `http://127.0.0.1:3001` | `Authorization: Bearer $API_KEY` |

最小验证：

```bash
# box 侧：建 box + 存一条 + 取回
curl -s localhost:7777/healthz
boxcall box_globes

# wm 侧：注册指向 box 的 artifact 节点
curl -s -X POST localhost:3001/api/v1/world/register \
  -H "Authorization: Bearer $API_KEY" -H 'content-type: application/json' \
  -d '{"domain":"box_probe","items":[
        {"id":"a1","name":"probe","type_hint":"artifact",
         "artifact_type":"report","content_ref":"box://km-wm-artifacts/item_xxx"}]}'
```

## 7. 反模式

| 别做 | 为什么 |
|---|---|
| 双向同步两个库 | 立刻产生两个 SoR 和永久漂移 |
| 把 box 当 wm 的存储后端 | box 无事务 / 无 join / 无范围谓词 |
| 把 wm 当 box 的检索层 | wm 的推理是架构缺口检测，不是语义搜索 |
| wm 的 9 类节点 1:1 映射 box 的 10 种 kind | 两套本体论不同层次，强映射会丢信息 |
