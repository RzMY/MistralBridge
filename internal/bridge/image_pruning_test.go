package bridge

import (
	"encoding/json"
	"fmt"
	"net/http"
	"reflect"
	"slices"
	"strings"
	"testing"
)

func TestImagePruningBatchBoundariesAndStableHistory(t *testing.T) {
	config := &imagePruningConfig{Enabled: true, Limit: 20, Strategy: "batch", BatchSize: 10}
	var previous []any
	for _, test := range []struct{ total, drop int }{{0, 0}, {20, 0}, {21, 10}, {22, 10}, {30, 10}, {31, 20}, {64, 50}, {102, 90}} {
		messages := make([]any, test.total)
		for i := range messages {
			chunk := map[string]any{"type": "image_url", "image_url": fmt.Sprintf("https://example.test/%d", i)}
			messages[i] = map[string]any{"role": "user", "content": []any{chunk}}
		}
		body := map[string]any{"messages": messages}
		report, err := config.prune(body)
		if err != nil || (report == nil) != (test.drop == 0) {
			t.Fatalf("total %d: report=%+v err=%v", test.total, report, err)
		}
		if report != nil && (report.Dropped != test.drop || report.Total != test.total || report.Kept != test.total-test.drop || len(report.Paths) != min(test.drop, maxDroppedFieldDetails)) {
			t.Fatalf("unexpected summary for %d images: %+v", test.total, report)
		}
		for i, message := range messages {
			chunk := message.(map[string]any)["content"].([]any)[0].(map[string]any)
			if i < test.drop {
				if !reflect.DeepEqual(chunk, map[string]any{"type": "text", "text": "[图片因数量上限已省略]"}) {
					t.Fatalf("total %d: expected stable placeholder at %d", test.total, i)
				}
			} else if chunk["image_url"] != fmt.Sprintf("https://example.test/%d", i) {
				t.Fatalf("total %d: lost image %d", test.total, i)
			}
		}
		if (test.total == 22 || test.total == 30) && !reflect.DeepEqual(previous, messages[:len(previous)]) {
			t.Fatalf("appending images changed the cached prefix at %d", test.total)
		}
		if again, err := config.prune(body); err != nil || again != nil {
			t.Fatalf("an already edited request was pruned twice: %v, %v", again, err)
		}
		previous = messages
	}
}

func TestImagePruningAfterRulesAcrossMessageShapes(t *testing.T) {
	raw := []byte(`{"messages":[
		{"role":"user","content":[{"type":"text","text":"https://example.test/1"},{"type":"image_url","image_url":{"url":"data:image/png;base64,secret-image","detail":"high"}}]},
		{"role":"assistant","content":null,"tool_calls":[{"id":"abc","type":"function","function":{"name":"read","arguments":{"type":"image_url","image_url":"keep-argument"}}}]},
		{"role":"tool","tool_call_id":"abc","content":[{"type":"resource","uri":"app://scan","content":{"type":"image_url","image_url":"https://example.test/2"}},{"type":"image_url","image_url":"https://example.test/3"}]},
		{"role":"user","content":[{"type":"image_url","image_url":null},{"type":"text","text":"last"}]}],
		"metadata":{"type":"image_url","image_url":"keep-metadata"}}`)
	disabled := false
	edits := &requestEditConfig{AutoDropIncompatible: &disabled, Rules: []requestEditRule{
		{Name: "append repeated image", Enabled: true, Action: "set", Target: "body", Path: "/messages/3/content/2", ValueJSON: `{"type":"image_url","image_url":"https://example.test/3"}`},
	}}
	config := &imagePruningConfig{Enabled: true, Limit: 2, Strategy: "sliding_window"}
	report := newRequestDropReport(nil, "")
	body, _, err := editCompletionRequestWithReport(raw, nil, edits, config, report)
	if err != nil {
		t.Fatal(err)
	}
	images := report.ImagePruning
	if report.Count != 0 || images == nil || images.Total != 4 || images.Dropped != 2 || images.Kept != 2 || !slices.Equal(images.Paths, []string{"/messages/0/content/1", "/messages/2/content/0/content"}) {
		t.Fatalf("unexpected report: %+v", images)
	}
	for _, kept := range []string{`"tool_call_id":"abc"`, `"uri":"app://scan"`, `"image_url":"keep-metadata"`, `"image_url":"keep-argument"`, `"text":"last"`, `"image_url":null`} {
		if !strings.Contains(string(body), kept) {
			t.Errorf("expected to keep %s", kept)
		}
	}
	summary, _ := json.Marshal(images)
	if strings.Contains(string(summary), "example.test") || strings.Contains(string(summary), "secret-image") || strings.Contains(string(body), "secret-image") || strings.Count(string(body), `"image_url":"https://example.test/3"`) != 2 {
		t.Fatalf("unexpected image contents or summary: %s, %s", body, summary)
	}
}

func TestImagePruningMappingDefaultsUpdatesAndPersistence(t *testing.T) {
	isolatedState(t)
	state.Models = []modelMapping{{ID: "legacy", ClientModel: "alias", UpstreamModel: "upstream", Enabled: true}}
	save := func(settings string, wantStatus int) *imagePruningConfig {
		t.Helper()
		extra := ""
		if settings != "" {
			extra = `,"image_pruning":` + settings
		}
		res := managementCall(t, "POST", "/models", `{"id":"legacy","client_model":"alias","upstream_model":"upstream","enabled":true`+extra+`}`)
		if res.StatusCode != wantStatus {
			t.Fatalf("save %s: %d %s", settings, res.StatusCode, res.Body)
		}
		return currentState().Models[0].ImagePruning
	}
	if p := save("", http.StatusOK); p != nil {
		t.Fatal("legacy model unexpectedly acquired an image policy")
	}
	p := save(`{"enabled":true}`, http.StatusOK)
	if *p != (imagePruningConfig{Enabled: true, Limit: 20, Strategy: "batch", BatchSize: 10}) {
		t.Fatalf("activation defaults: %+v", p)
	}
	edit := save(`{"limit":12,"batch_size":4}`, http.StatusOK)
	for _, invalid := range []string{`{"limit":0}`, `{"limit":2.5}`, `{"batch_size":13}`, `{"batch_size":0}`, `{"strategy":"unknown"}`} {
		if got := save(invalid, http.StatusBadRequest); *got != *edit {
			t.Fatal("an invalid edit changed the stored mapping")
		}
	}
	save(`{"enabled":false}`, http.StatusOK)
	stateLoaded = false
	p = save("", http.StatusOK)
	if p.Enabled || p.BatchSize != 4 || p.Limit != 12 {
		t.Fatalf("restart or legacy client reset mapping settings: %+v", p)
	}
	p = save(`{"enabled":true,"strategy":"sliding_window","limit":2}`, http.StatusOK)
	if !p.Enabled || p.Strategy != "sliding_window" || p.Limit != 2 {
		t.Fatalf("sliding window update: %+v", p)
	}
}
