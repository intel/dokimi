### Fixed

- **A question record whose id is not a string or a whole number is refused at `eval score checklist --questions` and `eval judge agreement --grounded --questions`** — exit 2 naming the file, the index of the record and what the id is (an array, an object, a boolean, or a number that is not whole), where an array or an object ended in `TypeError: unhashable type` (exit 5) and a boolean or a fraction was taken as an id. Whole numbers, `null` and `""` read as before.
