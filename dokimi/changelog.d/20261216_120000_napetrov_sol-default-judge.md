### Changed

- **Default models: answer with `claude-haiku-5-5`, judge with `gpt-6.2-sol`** — the answer model moves from
  `openai/gpt-6.1-sol` to `anthropic/claude-haiku-5-5`, and the judge (also the novelty extractor and the
  retention adjudicator, RAGAS and `eval score panel`) from `anthropic/claude-sonnet-5-5` to `openai/gpt-6.2-sol`.
  Sonnet was too expensive as a default judge. The generator stays `openai/gpt-6.1-sol`. Scores, deltas and
  costs taken with default flags before 2026-12-16 are not comparable with ones after; re-baseline.
  - **The default judge is never of the answerer's family.** `default_judge` skips a candidate of the
    answerer's vendor as well as the same model. A run whose answerer is an OpenAI model (for example
    `--model openai/gpt-6.1-sol`) has no default judge left and exits asking for `--judge-model`, as a run
    measuring the default judge already did.
  - **`--judge-provider anthropic` has no default judge.** It asks for `--judge-model`.
  - **`--judge-provider amazon-bedrock` takes `us.openai.gpt-6.2-sol`** for the bare name `gpt-6.2-sol`
    (Converse route), as it does `us.anthropic.*` for the Claude defaults.
  - **A bare Claude `--judge` model takes the Anthropic provider**, so `--judge claude-sonnet-5-5` still judges on
    Anthropic; a bare `--extract-model claude-*` or `gpt-*` takes its own vendor on a direct provider; on Bedrock it stays on Bedrock.
  - **A bare `--model` takes the answer provider, which is now Anthropic.** `--model gpt-4o` or a nested route
    such as `--model deepseek/deepseek-chat` with no provider prefix is sent to the Anthropic adapter. Name the
    provider in the model, as `--model openai/gpt-4o`; a nested route has no such spelling that keeps its old
    route (the `openai/` prefix changes the name sent).
- **`check_treatment_batch` pins the new judge** (`gpt-6.2-sol` on `openai`); batches judged before the change
  pass `--judge-model` and `--judge-provider`.
