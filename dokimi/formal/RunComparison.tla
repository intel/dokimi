(*
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
*)

----------------------------- MODULE RunComparison ---------------------------
CONSTANT CheckRubric
Required == {"run_identity", "plugin_same", "question_order", "question_text",
             "input_reference", "judge_identity", "sampling", "partial"}
Warnings == {"legacy_question_text", "legacy_judge", "legacy_config"}
Rubric == "expected_outcome"
Questions == {"q1", "q2"}
VARIABLES differences, missing, answerQuestions, controlScores, pluginScores, decision, sample
vars == <<differences, missing, answerQuestions, controlScores, pluginScores, decision, sample>>

Init ==
    /\ differences \in SUBSET (Required \cup {Rubric})
    /\ missing \in { {}, Warnings }
    /\ answerQuestions \in SUBSET Questions
    /\ controlScores \in SUBSET Questions
    /\ pluginScores \in SUBSET Questions
    /\ decision = "pending" /\ sample = {}

Compare ==
    /\ decision = "pending"
    /\ decision' = IF differences \intersect Required # {}
                      \/ (CheckRubric /\ Rubric \in differences)
                   THEN "refused"
                   ELSE IF missing # {} THEN "warned" ELSE "compared"
    /\ sample' = IF decision' = "refused" THEN {}
                 ELSE answerQuestions \intersect controlScores \intersect pluginScores
    /\ UNCHANGED <<differences, missing, answerQuestions, controlScores, pluginScores>>

Next == Compare \/ (decision # "pending" /\ UNCHANGED vars)
Spec == Init /\ [][Next]_vars

OnlyComparableAccepted ==
    decision \in {"compared", "warned"} => differences = {}
LegacyEvidenceWarns == decision = "compared" => missing = {}
SampleUsesCompleteAnswerPairs ==
    IF decision \in {"compared", "warned"}
    THEN \A q \in Questions : (q \in sample)
         <=> (q \in answerQuestions /\ q \in controlScores /\ q \in pluginScores)
    ELSE sample = {}

=============================================================================
