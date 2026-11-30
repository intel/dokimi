### Fixed

- **`skill novelty` spans and walkthrough match what the commands do** — indented code or a Setext heading may
  follow a closed fence, an ATX heading or another Setext heading without a blank line; four-space indented
  backticks after a blank line are code, not a fence, and an ATX heading may be indented up to three spaces.
  `dangling_fence` now reads the text through `segment`, so a stitched bundle cannot open a fence that
  `segment` does not see, and `_stitch` keeps the first line's indentation. Span ids shift for artifacts that
  use these forms. The walkthrough now says that `analyze --max-usd` stopped in measurement leaves
  `novelty.partial.json`, that sole carriers are in `novelty.json` under `views.sole_carriers`
  (not in `annotated.html`), and that `probe` files carry no `run_config`.
