### Changed

- **`entry_points` may be omitted from `repo-eval.yaml` when every task uses a built-in `dokimi:` grader other than `dokimi:hidden_tests`.** Only `eval_dir` and `tasks` must come together. A repository grader still needs `entry_points.grade` (`entry_points/grade: required` names the tasks), and `dokimi:hidden_tests` still needs `entry_points.test`. The manifest schema drops the `entry_points` dependency of `eval_dir` and `tasks`, which only widens the schema.
