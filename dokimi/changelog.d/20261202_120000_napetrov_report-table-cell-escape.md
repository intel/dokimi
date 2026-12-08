### Fixed

- **Markdown report tables keep their rows when a value holds a pipe or a line break.** The Top and Bottom 10, Performance by Topic and Question Source, and Failure Analysis tables escape pipes and the backslashes immediately before them in plain text. Line breaks in question text, IDs, labels, diagnoses, descriptions, and evidence become spaces. Scores stay in their columns.
