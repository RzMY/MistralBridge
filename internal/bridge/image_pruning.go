package bridge

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
)

type imagePruningConfig struct {
	Enabled   bool   `json:"enabled"`
	Limit     int    `json:"limit"`
	Strategy  string `json:"strategy"`
	BatchSize int    `json:"batch_size"`
}

func (p *imagePruningConfig) updated(raw json.RawMessage) (*imagePruningConfig, error) {
	if len(raw) == 0 {
		return p, nil
	}
	if bytes.Equal(bytes.TrimSpace(raw), []byte("null")) {
		return nil, nil
	}
	config := imagePruningConfig{Limit: 20, Strategy: "batch", BatchSize: 10}
	if p != nil {
		config = *p
	}
	if err := decodeEditJSON(raw, &config); err != nil {
		return nil, errors.New("图片丢弃配置无效，上限和每批数量须为整数")
	}
	return &config, config.validate()
}

func (p imagePruningConfig) validate() error {
	if p.Limit < 1 {
		return errors.New("图片上限须为正整数")
	}
	if p.Strategy != "batch" && p.Strategy != "sliding_window" {
		return errors.New("请选择批量裁剪或滑动窗口策略")
	}
	if p.Strategy == "batch" && (p.BatchSize < 1 || p.BatchSize > p.Limit) {
		return errors.New("每批丢弃数量须在 1 张与图片上限之间")
	}
	return nil
}

type imagePruningReport struct {
	Total   int      `json:"total"`
	Kept    int      `json:"kept"`
	Dropped int      `json:"dropped"`
	Paths   []string `json:"paths"`
}

type messageImage struct {
	chunk        map[string]any
	messageIndex int
	partIndex    int
	inResource   bool
}

// Only walk the image-bearing positions of Mistral's ContentChunk schema.
func messageImages(body map[string]any) []messageImage {
	var images []messageImage
	messages, _ := body["messages"].([]any)
	for i, item := range messages {
		message, _ := item.(map[string]any)
		content, _ := message["content"].([]any)
		for j, part := range content {
			chunk, _ := part.(map[string]any)
			inResource := chunk["type"] == "resource"
			if inResource {
				chunk, _ = chunk["content"].(map[string]any)
			}
			source := chunk["image_url"]
			if object, ok := source.(map[string]any); ok {
				source = object["url"]
			}
			if url, ok := source.(string); chunk["type"] == "image_url" && ok && url != "" {
				images = append(images, messageImage{chunk, i, j, inResource})
			}
		}
	}
	return images
}

func (p *imagePruningConfig) prune(body map[string]any) (*imagePruningReport, error) {
	if p == nil || !p.Enabled {
		return nil, nil
	}
	if err := p.validate(); err != nil {
		return nil, err
	}
	images := messageImages(body)
	drop := len(images) - p.Limit
	if drop <= 0 {
		return nil, nil
	}
	if p.Strategy == "batch" {
		// Round the excess up to whole batches so replays of growing history
		// keep the same prefix until the next batch boundary.
		drop = ((drop-1)/p.BatchSize + 1) * p.BatchSize
	}
	report := &imagePruningReport{Total: len(images), Kept: len(images) - drop, Dropped: drop}
	for _, image := range images[:drop] {
		clear(image.chunk)
		image.chunk["type"] = "text"
		image.chunk["text"] = "[图片因数量上限已省略]"
		if len(report.Paths) < maxDroppedFieldDetails {
			path := fmt.Sprintf("/messages/%d/content/%d", image.messageIndex, image.partIndex)
			if image.inResource {
				path += "/content"
			}
			report.Paths = append(report.Paths, path)
		}
	}
	return report, nil
}
