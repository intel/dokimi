### Fixed

- **Markdown report tables keep their rows when a value holds a pipe or a line break.** The question text, question ID, topic or source label, failure diagnosis, description and evidence of the Top and Bottom 10, Performance by Topic and Question Source, and Failure Analysis tables are now escaped as table cells: a `|` prints as `\|` and a line break as a space. Before, a question text with a `|` added columns to its row, and one with a line break ended the row early. Numbers and the other cells print as before.
