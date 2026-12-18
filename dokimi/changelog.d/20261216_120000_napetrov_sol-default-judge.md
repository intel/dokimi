### Changed

- **Default models: answer with `claude-haiku-5-5`, judge with `gpt-6.2-sol`** — the answer model moves from
  `openai/gpt-6.1-sol` to `anthropic/claude-haiku-5-5`, and the judge (also the novelty extractor and the
  retention adjudicator, RAGAS and `eval score panel`) from `anthropic/claude-sonnet-5-5` to `openai/gpt-6.2-sol`.
  Haiku reduces answer costs at list prices. Both judges list at $2 / $10 per MTok.
  The generator stays `openai/gpt-6.1-sol`. Scores, deltas and
  costs taken with default flags before 2026-12-16 are not comparable with ones after; re-baseline.
  - **API defaults skip the answerer's vendor.** An OpenAI answerer needs an explicit judge.
    With `claude-cli`, judging defaults to a different Claude model on the same signed-in CLI.
  - **`--judge-provider anthropic` has no default judge.** It asks for `--judge-model`.
  - **`--judge-provider amazon-bedrock` takes `us.openai.gpt-6.2-sol`** for the bare name `gpt-6.2-sol`
    (Converse route), as it does `us.anthropic.*` for the Claude defaults.
  - **Bare Claude and OpenAI model IDs (`gpt-`, `o1`, `o3`, `o4`, `chatgpt-`) select their API
    on direct routes.** Explicit providers take precedence.
    Bare novelty extractors stay on their configured CLI or gateway. Nested LiteLLM routes keep the OpenAI adapter.
  - **LiteLLM 1.112.0 or newer** supplies list prices for the default judge on OpenAI and Bedrock.
- **`check_treatment_batch` pins the new judge** (`gpt-6.2-sol` on `openai`); batches judged before the change
  pass `--judge-model` and `--judge-provider`.
