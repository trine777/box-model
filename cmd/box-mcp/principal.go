package main

// RSN-022 (box 侧): 统一身份 / trace 传播。
//
// box 的鉴权仍是 Bearer token / tailnet（不变），这里只做**归属记录**：
//
//	X-Caller-ID       谁授权的
//	X-Agent-Framework 执行框架（codex / claude-code / script）
//	X-Agent-Model     模型
//	X-Trace-ID        跨系统追踪 id（缺失时生成）
//
// 归属信息写入：
//   - Item.StoredBy（store/replace）
//   - TraceStep.Args（append_event 自动合并）
// 不做提权：caller 不会因为 header 改变鉴权结果。

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"net/http"
)

type principal struct {
	CallerID  string
	Framework string
	Model     string
	AgentID   string
	TraceID   string
}

func (p principal) fields() map[string]any {
	m := map[string]any{"trace_id": p.TraceID}
	if p.CallerID != "" {
		m["caller_id"] = p.CallerID
	}
	if p.Framework != "" {
		m["framework"] = p.Framework
	}
	if p.Model != "" {
		m["model"] = p.Model
	}
	if p.AgentID != "" {
		m["agent_id"] = p.AgentID
	}
	return m
}

type principalCtxKey struct{}

func randomTraceID() string {
	var b [16]byte
	_, _ = rand.Read(b[:])
	return hex.EncodeToString(b[:])
}

func principalFromHeaders(h http.Header) principal {
	p := principal{
		CallerID:  h.Get("X-Caller-ID"),
		Framework: h.Get("X-Agent-Framework"),
		Model:     h.Get("X-Agent-Model"),
		TraceID:   h.Get("X-Trace-ID"),
	}
	if p.CallerID != "" && p.Framework != "" && p.Model != "" {
		p.AgentID = p.CallerID + "/" + p.Framework + "/" + p.Model
	}
	if p.TraceID == "" {
		p.TraceID = randomTraceID()
	}
	return p
}

// withPrincipal parses attribution headers, echoes the trace id, and stores the
// principal in the request context so tool handlers can read it.
func withPrincipal(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		p := principalFromHeaders(r.Header)
		w.Header().Set("X-Trace-ID", p.TraceID)
		next.ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), principalCtxKey{}, p)))
	})
}

func principalFromContext(ctx context.Context) (principal, bool) {
	p, ok := ctx.Value(principalCtxKey{}).(principal)
	return p, ok
}
