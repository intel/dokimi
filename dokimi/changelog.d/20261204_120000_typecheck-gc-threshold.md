### Fixed

- **The `dokimi:typecheck` grader leaves Python's garbage collector as it found it** — mypy, which the
  grader runs in-process, sets `gc.set_threshold(200000, 30, 30)` for the whole process and nothing
  restored it, so a long-lived process that grades many tasks (`repo run`, a test worker) piled up the
  ~190k objects in reference cycles each grade leaves: about 1.1 GB after 32 grades and one collection
  pause of 6-7 s on whatever ran next. The grade now restores the thresholds, as it already did the
  recursion limit, and collects mypy's garbage before it returns.
