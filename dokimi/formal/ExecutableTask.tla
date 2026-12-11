(*
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
*)

----------------------------- MODULE ExecutableTask ------------------------
CONSTANT CleanupAfterStartFailure
VARIABLES phase, container, removeAttempted, verified, verdict
vars == <<phase, container, removeAttempted, verified, verdict>>

Init ==
    /\ phase = "build"
    /\ container = FALSE /\ removeAttempted = FALSE
    /\ verified = FALSE /\ verdict = "none"

Build(success) ==
    /\ phase = "build"
    /\ phase' = IF success THEN "start" ELSE "done"
    /\ verdict' = IF success THEN "none" ELSE "error"
    /\ UNCHANGED <<container, removeAttempted, verified>>

Create ==
    /\ phase = "start"
    /\ phase' = "setup" /\ container' = TRUE
    /\ UNCHANGED <<removeAttempted, verified, verdict>>

Setup(success) ==
    /\ phase = "setup"
    /\ phase' = IF success THEN "solve"
                 ELSE IF CleanupAfterStartFailure THEN "cleanup" ELSE "done"
    /\ verdict' = IF success THEN "none" ELSE "error"
    /\ UNCHANGED <<container, removeAttempted, verified>>

Solve(outcome) ==
    /\ phase = "solve"
    /\ phase' = IF outcome = "ok" THEN "verify" ELSE "cleanup"
    /\ verdict' = IF outcome = "ok" THEN "none" ELSE outcome
    /\ UNCHANGED <<container, removeAttempted, verified>>

Verify(outcome) ==
    /\ phase = "verify"
    /\ phase' = "cleanup" /\ verdict' = outcome
    /\ verified' = (outcome \in {"pass", "fail"})
    /\ UNCHANGED <<container, removeAttempted>>

Cleanup(removed) ==
    /\ phase = "cleanup"
    /\ phase' = "done" /\ removeAttempted' = TRUE /\ container' = ~removed
    /\ UNCHANGED <<verified, verdict>>

Next ==
    \/ \E success \in BOOLEAN : Build(success) \/ Setup(success)
    \/ Create
    \/ \E outcome \in {"ok", "timeout", "error"} : Solve(outcome)
    \/ \E outcome \in {"pass", "fail", "timeout", "error"} : Verify(outcome)
    \/ \E removed \in BOOLEAN : Cleanup(removed)
    \/ phase = "done" /\ UNCHANGED vars

Spec == Init /\ [][Next]_vars /\ WF_vars(Next)
PassRequiresVerification == verdict = "pass" => verified
RemovalAttempted == phase = "done" /\ container => removeAttempted
EventuallySettles == <>(phase = "done")

=============================================================================
