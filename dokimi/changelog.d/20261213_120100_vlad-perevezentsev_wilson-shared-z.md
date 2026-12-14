### Changed

- **`repo report`'s `ci95` and `agent run`'s `pass_rate_ci95` come from the shared Wilson interval.** `repo report` kept its own copy with z = 1.959964; the shared one uses the exact 95% z, so at 890 or more cells an end can move by 0.0001 (83 of 890: 0.1142 is now 0.1141). Below that the values are unchanged (#229 P3-1).
