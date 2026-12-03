### Changed

- **Internal refactor of the Markdown report, no behaviour change.** `ReportGenerator._format_markdown` now builds each section (header, overall statistics, integrity warning, top and bottom questions, deltas, topics, sources, failure analysis, recommendations) in its own helper. The report text, its section order and its tables are unchanged.
