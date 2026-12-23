### Changed

- **`dokimi eval graph` uses `amazon-bedrock/us.anthropic.claude-sonnet-5-5` by default for `--extract-model`**, the same model `eval coverage` maps with, instead of the judge default. Pass `--extract-model openai/gpt-6.2-sol` to use the previous default. Check `provenance.model` before comparing graphs built with different authors (#331).

### Fixed

- **`dokimi eval graph` no longer emits a `Goal:` restatement as a core need.** The node is dropped after the call, its edges with it, and the count is recorded as `removed.goal_label` in the graph's provenance (#331).
- **`dokimi eval graph` asks the model once more when a reply is unusable** (not JSON, or no need node) before it fails. The retry is billed to `--max-usd` and `--max-calls` like the first call. If `--max-usd` cannot price the first reply, an unusable reply fails without a retry (#331).
