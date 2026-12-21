### Fixed

- **An empty value in a code-span table cell is an empty cell.** `code_cell('')` (`dokimi.markdown_cell`, re-exported by `report/fmt.py`, and `report summary`'s claim and matched columns) wrote two backticks in a row, which CommonMark reads as two literal backticks, so the cell displayed `` `` ``. It now writes the empty string, which a table reads back as the empty value. A value of white space only keeps its code span (`' '` is `` ` ` ``).
