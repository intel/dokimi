### Fixed

- **A Wilson interval over no trial is `[0, 1]` everywhere.** `tasks run`'s `pass_rate_ci` of a harness with no scored cell and `repo security`'s `ci95` of a class in an arm with no measured cell were `null`; the judge-validity `accuracy_ci` with no graded pair was `[0, 0]`, a conclusive zero; the shared formula raised `ZeroDivisionError` at no trial. All of them now give `[0, 1]`, as `agent run`'s `pass_rate_ci95` already did (#229 P3-1).
