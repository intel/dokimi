### Fixed

- **Markdown report tables keep their rows when an arm, harness, run, model, product, task or condition name holds a pipe.** The name cells of the arms, plugin-delta, task-run, subject scorecard, model-comparison, single-condition and delivery tables are now escaped as table cells: a `|` prints as `\|`, a line break as a space. Before, such a name added columns to its row. Numbers and the other cells print as before.
