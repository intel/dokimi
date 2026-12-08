### Fixed

- **`dokimi:hidden_tests` and `dokimi:command` put the workspace back as the agent left it after a grade.** The hidden files they copy in stayed there, so a regrade of the run read them as the agent's own changes and could give another verdict. The agent's copy of each hidden path returns, a staged file it lacked is removed, and a link on the way to a path is never followed.
  Older runs may still contain grader files. Rerun the original task or remove the leftover grader files before comparing regrades.
