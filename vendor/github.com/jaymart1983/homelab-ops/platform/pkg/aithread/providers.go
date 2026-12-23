package aithread

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"strings"
	"time"
)

const (
	// BoundlessBaseURL is the official OpenAI-compatible Boundless Network inference endpoint (Zero Data Retention).
	BoundlessBaseURL = "https://api.inference.boundless.network/v1"
)

// OpenAICompatProvider calls any OpenAI-compatible /chat/completions endpoint
// (including Boundless Network, vLLM, LiteLLM, or Gemini's OpenAI compatibility endpoint)
// with real SSE streaming, reasoning_effort, tool calling, and token usage reporting.
type OpenAICompatProvider struct {
	ProviderLabel   string
	BaseURL         string
	APIKey          string
	Model           string
	ReasoningEffort string
	HTTPClient      *http.Client
}

// NewBoundlessProvider constructs an OpenAICompatProvider preconfigured for https://boundless.network.
func NewBoundlessProvider(apiKey, model string) *OpenAICompatProvider {
	if strings.TrimSpace(model) == "" {
		model = "deepseek/deepseek-v4.1-flash"
	}
	return &OpenAICompatProvider{
		ProviderLabel: "boundless",
		BaseURL:       BoundlessBaseURL,
		APIKey:        strings.TrimSpace(apiKey),
		Model:         strings.TrimSpace(model),
		HTTPClient:    &http.Client{Timeout: 180 * time.Second},
	}
}

// NewOpenAICompatProvider constructs a generic OpenAI-compatible provider.
func NewOpenAICompatProvider(label, baseURL, apiKey, model string) *OpenAICompatProvider {
	if strings.TrimSpace(label) == "" {
		label = "openai-compat"
	}
	return &OpenAICompatProvider{
		ProviderLabel: strings.TrimSpace(label),
		BaseURL:       strings.TrimRight(strings.TrimSpace(baseURL), "/"),
		APIKey:        strings.TrimSpace(apiKey),
		Model:         strings.TrimSpace(model),
		HTTPClient:    &http.Client{Timeout: 180 * time.Second},
	}
}

func (p *OpenAICompatProvider) Name() string {
	lbl := p.ProviderLabel
	if lbl == "" {
		lbl = "openai-compat"
	}
	return lbl + ":" + p.Model
}

func (p *OpenAICompatProvider) StreamTurn(ctx context.Context, req TurnRequest, onEvent func(StreamEvent)) (TurnResult, error) {
	if p.APIKey == "" {
		return TurnResult{}, fmt.Errorf("%s API key is not configured", p.ProviderLabel)
	}
	if p.BaseURL == "" {
		return TurnResult{}, errors.New("base URL is not configured")
	}
	model := strings.TrimSpace(req.Model)
	if model == "" {
		model = p.Model
	}
	effort := strings.TrimSpace(req.ReasoningEffort)
	if effort == "" {
		effort = p.ReasoningEffort
	}

	msgs := make([]map[string]any, 0, len(req.History)+1)
	if strings.TrimSpace(req.SystemPrompt) != "" {
		msgs = append(msgs, map[string]any{"role": "system", "content": req.SystemPrompt})
	}
	for _, m := range req.History {
		role := m.Role
		if role != "user" && role != "assistant" && role != "system" && role != "tool" {
			role = "user"
		}
		entry := map[string]any{"role": role, "content": m.Content}
		if role == "tool" && m.Metadata != nil {
			if tcID, ok := m.Metadata["tool_call_id"].(string); ok && tcID != "" {
				entry["tool_call_id"] = tcID
			}
		}
		msgs = append(msgs, entry)
	}

	payload := map[string]any{
		"model":          model,
		"messages":       msgs,
		"stream":         true,
		"stream_options": map[string]any{"include_usage": true},
	}
	if effort != "" {
		payload["reasoning_effort"] = effort
	}
	if req.MaxTokens > 0 {
		payload["max_tokens"] = req.MaxTokens
	}
	if len(req.Tools) > 0 {
		tools := make([]map[string]any, 0, len(req.Tools))
		for _, t := range req.Tools {
			params := t.Parameters
			if params == nil {
				params = map[string]any{"type": "object", "properties": map[string]any{}}
			}
			tools = append(tools, map[string]any{
				"type": "function",
				"function": map[string]any{
					"name":        t.Name,
					"description": t.Description,
					"parameters":  params,
				},
			})
		}
		payload["tools"] = tools
	}

	body, err := json.Marshal(payload)
	if err != nil {
		return TurnResult{}, err
	}

	endpoint := strings.TrimRight(p.BaseURL, "/") + "/chat/completions"
	httpReq, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader(body))
	if err != nil {
		return TurnResult{}, err
	}
	httpReq.Header.Set("Content-Type", "application/json")
	httpReq.Header.Set("Accept", "text/event-stream")
	httpReq.Header.Set("Authorization", "Bearer "+p.APIKey)

	client := p.HTTPClient
	if client == nil {
		client = &http.Client{Timeout: 180 * time.Second}
	}
	resp, err := client.Do(httpReq)
	if err != nil {
		return TurnResult{}, err
	}
	defer resp.Body.Close()

	if resp.StatusCode != http.StatusOK {
		errBytes, _ := io.ReadAll(io.LimitReader(resp.Body, 4096))
		return TurnResult{}, fmt.Errorf("%s HTTP %d: %s", p.ProviderLabel, resp.StatusCode, strings.TrimSpace(string(errBytes)))
	}

	ct := strings.ToLower(resp.Header.Get("Content-Type"))
	if strings.Contains(ct, "application/json") {
		return p.parseNonStreamResponse(resp.Body, model, onEvent)
	}
	return p.parseSSEStream(resp.Body, model, onEvent)
}

func (p *OpenAICompatProvider) parseNonStreamResponse(r io.Reader, model string, onEvent func(StreamEvent)) (TurnResult, error) {
	var parsed struct {
		Model   string `json:"model"`
		Choices []struct {
			Message struct {
				Content          string `json:"content"`
				ReasoningContent string `json:"reasoning_content"`
				Reasoning        string `json:"reasoning"`
				ToolCalls        []struct {
					ID       string `json:"id"`
					Function struct {
						Name      string `json:"name"`
						Arguments string `json:"arguments"`
					} `json:"function"`
				} `json:"tool_calls"`
			} `json:"message"`
		} `json:"choices"`
		Usage *struct {
			PromptTokens     int `json:"prompt_tokens"`
			CompletionTokens int `json:"completion_tokens"`
			TotalTokens      int `json:"total_tokens"`
		} `json:"usage"`
	}
	if err := json.NewDecoder(r).Decode(&parsed); err != nil {
		return TurnResult{}, err
	}
	res := TurnResult{
		Model:    parsed.Model,
		Metadata: map[string]any{"provider": p.ProviderLabel},
	}
	if res.Model == "" {
		res.Model = model
	}
	if len(parsed.Choices) > 0 {
		m := parsed.Choices[0].Message
		res.Content = m.Content
		res.Thinking = m.ReasoningContent
		if res.Thinking == "" {
			res.Thinking = m.Reasoning
		}
		if onEvent != nil {
			if res.Thinking != "" {
				onEvent(StreamEvent{ThinkingDelta: res.Thinking})
			}
			if res.Content != "" {
				onEvent(StreamEvent{Delta: res.Content})
			}
		}
		for _, tc := range m.ToolCalls {
			call := ToolCall{
				ID:      tc.ID,
				Name:    tc.Function.Name,
				RawArgs: tc.Function.Arguments,
			}
			_ = json.Unmarshal([]byte(tc.Function.Arguments), &call.Arguments)
			res.ToolCalls = append(res.ToolCalls, call)
			if onEvent != nil {
				c := call
				onEvent(StreamEvent{ToolCall: &c})
			}
		}
	}
	if parsed.Usage != nil {
		res.Usage = &TokenUsage{
			InputTokens:  parsed.Usage.PromptTokens,
			OutputTokens: parsed.Usage.CompletionTokens,
			TotalTokens:  parsed.Usage.TotalTokens,
		}
	}
	return res, nil
}

func (p *OpenAICompatProvider) parseSSEStream(r io.Reader, model string, onEvent func(StreamEvent)) (TurnResult, error) {
	scanner := bufio.NewScanner(r)
	scanner.Buffer(make([]byte, 0, 64*1024), 2*1024*1024)

	var contentBuf strings.Builder
	var thinkingBuf strings.Builder
	type partialTC struct {
		id   string
		name string
		args strings.Builder
	}
	tcMap := map[int]*partialTC{}
	var tcOrder []int
	var usage *TokenUsage
	actualModel := model

	for scanner.Scan() {
		line := strings.TrimSpace(scanner.Text())
		if line == "" || !strings.HasPrefix(line, "data:") {
			continue
		}
		data := strings.TrimSpace(strings.TrimPrefix(line, "data:"))
		if data == "[DONE]" {
			break
		}
		var chunk struct {
			Model   string `json:"model"`
			Choices []struct {
				Delta struct {
					Content          string `json:"content"`
					ReasoningContent string `json:"reasoning_content"`
					Reasoning        string `json:"reasoning"`
					ToolCalls        []struct {
						Index    int    `json:"index"`
						ID       string `json:"id"`
						Function struct {
							Name      string `json:"name"`
							Arguments string `json:"arguments"`
						} `json:"function"`
					} `json:"tool_calls"`
				} `json:"delta"`
			} `json:"choices"`
			Usage *struct {
				PromptTokens     int `json:"prompt_tokens"`
				CompletionTokens int `json:"completion_tokens"`
				TotalTokens      int `json:"total_tokens"`
			} `json:"usage"`
		}
		if err := json.Unmarshal([]byte(data), &chunk); err != nil {
			continue
		}
		if chunk.Model != "" {
			actualModel = chunk.Model
		}
		if chunk.Usage != nil {
			usage = &TokenUsage{
				InputTokens:  chunk.Usage.PromptTokens,
				OutputTokens: chunk.Usage.CompletionTokens,
				TotalTokens:  chunk.Usage.TotalTokens,
			}
		}
		for _, ch := range chunk.Choices {
			think := ch.Delta.ReasoningContent
			if think == "" {
				think = ch.Delta.Reasoning
			}
			if think != "" {
				thinkingBuf.WriteString(think)
				if onEvent != nil {
					onEvent(StreamEvent{ThinkingDelta: think})
				}
			}
			if ch.Delta.Content != "" {
				contentBuf.WriteString(ch.Delta.Content)
				if onEvent != nil {
					onEvent(StreamEvent{Delta: ch.Delta.Content})
				}
			}
			for _, tc := range ch.Delta.ToolCalls {
				pt, exists := tcMap[tc.Index]
				if !exists {
					pt = &partialTC{}
					tcMap[tc.Index] = pt
					tcOrder = append(tcOrder, tc.Index)
				}
				if tc.ID != "" {
					pt.id = tc.ID
				}
				if tc.Function.Name != "" {
					pt.name += tc.Function.Name
				}
				if tc.Function.Arguments != "" {
					pt.args.WriteString(tc.Function.Arguments)
				}
			}
		}
	}
	if err := scanner.Err(); err != nil {
		return TurnResult{}, err
	}

	var calls []ToolCall
	for _, idx := range tcOrder {
		pt := tcMap[idx]
		raw := pt.args.String()
		call := ToolCall{ID: pt.id, Name: pt.name, RawArgs: raw}
		if raw != "" {
			_ = json.Unmarshal([]byte(raw), &call.Arguments)
		}
		calls = append(calls, call)
		if onEvent != nil {
			c := call
			onEvent(StreamEvent{ToolCall: &c})
		}
	}

	return TurnResult{
		Content:   contentBuf.String(),
		Thinking:  thinkingBuf.String(),
		ToolCalls: calls,
		Usage:     usage,
		Model:     actualModel,
		Metadata:  map[string]any{"provider": p.ProviderLabel, "model": actualModel},
	}, nil
}
