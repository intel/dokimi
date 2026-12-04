### Fixed

- **The `dokimi:typecheck` grader leaves Python's garbage collector as it found it** — mypy, which
  the grader runs in-process, sets `gc.set_threshold(200000, 30, 30)` for the whole process, and on
  its first build a blocking error (a listed file that does not parse) left automatic collection
  off. A process that called the grader many times, such as a test worker, piled up the ~190k
  objects in reference cycles each grade leaves: about 1.1 GB after 32 grades and one collection
  pause of 6-7 s on whatever ran next. The grade now restores the thresholds and whether collection
  is on, and collects mypy's garbage before it returns. `repo run` grades each task in its own
  process and was not affected.
