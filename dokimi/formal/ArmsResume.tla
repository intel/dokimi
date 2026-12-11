(*
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
*)

----------------------------- MODULE ArmsResume -----------------------------
EXTENDS Naturals
CONSTANT CheckFingerprint
Questions == 1..2
Outcomes == {"incomplete", "complete", "missing_material"}
Empty == [q \in Questions |-> "absent"]

VARIABLES phase, rows, checkpoint, reused, sameIdentity, calls, retried
vars == <<phase, rows, checkpoint, reused, sameIdentity, calls, retried>>

Init ==
    /\ phase = "initial"
    /\ rows = Empty /\ checkpoint = Empty
    /\ reused = {} /\ sameIdentity = TRUE
    /\ calls = Empty /\ retried = {}

Answered(q, outcome) ==
    /\ phase \in {"initial", "resumed"}
    /\ rows[q] = "absent"
    /\ rows' = [rows EXCEPT ![q] = outcome]
    /\ calls' = [calls EXCEPT ![q] = "paid"]
    /\ retried' = IF calls[q] = "paid" THEN retried \cup {q} ELSE retried
    /\ UNCHANGED <<phase, checkpoint, reused, sameIdentity>>

Save ==
    /\ phase = "initial" /\ rows # checkpoint
    /\ checkpoint' = rows
    /\ UNCHANGED <<phase, rows, reused, sameIdentity, calls, retried>>

Interrupt ==
    /\ phase = "initial"
    /\ phase' = "interrupted" /\ rows' = Empty
    /\ UNCHANGED <<checkpoint, reused, sameIdentity, calls, retried>>

Restore(identity) ==
    /\ phase = "interrupted"
    /\ sameIdentity' = identity
    /\ IF (~identity /\ CheckFingerprint) \/ checkpoint = Empty
          \/ \E q \in Questions : checkpoint[q] = "missing_material"
       THEN /\ phase' = "refused" /\ reused' = {} /\ rows' = Empty
       ELSE /\ phase' = "resumed"
            /\ reused' = {q \in Questions : checkpoint[q] = "complete"}
            /\ rows' = [q \in Questions |-> IF q \in reused' THEN "complete" ELSE "absent"]
    /\ UNCHANGED <<checkpoint, calls, retried>>

Finish ==
    /\ phase = "resumed"
    /\ \A q \in Questions : rows[q] # "absent"
    /\ phase' = "finished"
    /\ UNCHANGED <<rows, checkpoint, reused, sameIdentity, calls, retried>>

Terminal == phase \in {"refused", "finished"}
Next ==
    \/ \E q \in Questions, outcome \in Outcomes : Answered(q, outcome)
    \/ Save \/ Interrupt \/ Finish
    \/ \E identity \in BOOLEAN : Restore(identity)
    \/ Terminal /\ UNCHANGED vars

Spec == Init /\ [][Next]_vars /\ WF_vars(Next)
CompatibleResume == phase \in {"resumed", "finished"} => sameIdentity
OnlyCompleteRowsReused ==
    \A q \in reused : checkpoint[q] = "complete" /\ rows[q] = "complete"
SavedRowsAreNotRebilled == reused \intersect retried = {}
AllQuestionsAccountedFor ==
    phase = "finished" => \A q \in Questions : rows[q] # "absent"
ResumeSettles == <>Terminal

=============================================================================
