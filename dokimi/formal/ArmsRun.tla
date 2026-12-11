(*
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
*)

------------------------------ MODULE ArmsRun -------------------------------
EXTENDS Naturals, Sequences

CONSTANTS QuestionCount, ArmCount, PreserveEvaluationOrder
ASSUME /\ QuestionCount \in Nat \ {0}
       /\ ArmCount \in Nat \ {0, 1}
       /\ PreserveEvaluationOrder \in BOOLEAN

Questions == 1..QuestionCount
Arms == 1..ArmCount
Baseline == 1
Treatments == Arms \ {Baseline}
InputOrder == [i \in Questions |-> i]
Cells == Questions \X Arms
AnswerResults == {"pending", "answered", "failed"}
JudgeResults == {"pending", "scored", "failed", "skipped"}

VARIABLES phase, withJudge, answers, scores, judgeFinished, artifact
vars == <<phase, withJudge, answers, scores, judgeFinished, artifact>>

EmptyArtifact == [answerOrder |-> <<>>, evaluationOrder |-> <<>>,
                  pairedQuestions |-> [a \in Treatments |-> {}]]

Init ==
    /\ phase = "answering"
    /\ withJudge \in BOOLEAN
    /\ answers = [cell \in Cells |-> "pending"]
    /\ scores = [cell \in Cells |-> "pending"]
    /\ judgeFinished = <<>>
    /\ artifact = EmptyArtifact

\* A worker handles arms in order for one question. Different questions can
\* advance independently. A handled provider error still completes the cell.
Answer(q, a) ==
    /\ phase = "answering"
    /\ answers[q, a] = "pending"
    /\ \A prev \in 1..(a - 1) : answers[q, prev] # "pending"
    /\ \E result \in {"answered", "failed"} :
           answers' = [answers EXCEPT ![q, a] = result]
    /\ UNCHANGED <<phase, withJudge, scores, judgeFinished, artifact>>

AnsweredQuestions == {q \in Questions : \A a \in Arms : answers[q, a] # "pending"}
AnswersFinished == AnsweredQuestions = Questions
ScoresFinished == \A cell \in Cells : scores[cell] # "pending"

BeginJudging ==
    /\ phase = "answering"
    /\ withJudge /\ AnswersFinished
    /\ phase' = "judging"
    /\ UNCHANGED <<withJudge, answers, scores, judgeFinished, artifact>>

Judge(q, a) ==
    /\ phase = "judging"
    /\ scores[q, a] = "pending"
    /\ \A prev \in 1..(a - 1) : scores[q, prev] # "pending"
    /\ \E result \in IF answers[q, a] = "answered"
                    THEN {"scored", "failed"} ELSE {"skipped"} :
           scores' = [scores EXCEPT ![q, a] = result]
    /\ judgeFinished' = IF a = ArmCount THEN Append(judgeFinished, q)
                         ELSE judgeFinished
    /\ UNCHANGED <<phase, withJudge, answers, artifact>>

ScoredFor(q, a) == scores[q, a] = "scored"

\* Each evaluation row supplies both scores for a pair. Keep the question
\* identities so the model can check the sample independently of score values.
PairedQuestions(order, a) ==
    LET eligible == {i \in 1..Len(order) :
                         ScoredFor(order[i], Baseline) /\ ScoredFor(order[i], a)}
    IN {order[i] : i \in eligible}

Publish ==
    /\ \/ /\ phase = "answering" /\ ~withJudge /\ AnswersFinished
       \/ /\ phase = "judging" /\ ScoresFinished
    /\ LET evaluationOrder == IF ~withJudge THEN <<>>
                               ELSE IF PreserveEvaluationOrder THEN InputOrder
                               ELSE judgeFinished
       IN artifact' = [answerOrder |-> SelectSeq(InputOrder,
                                                 LAMBDA q : q \in AnsweredQuestions),
                       evaluationOrder |-> evaluationOrder,
                       pairedQuestions |-> [a \in Treatments |->
                                                 PairedQuestions(evaluationOrder, a)]]
    /\ phase' = "published"
    /\ UNCHANGED <<withJudge, answers, scores, judgeFinished>>

\* An unhandled error can stop the command before the JSON artifact is saved.
Abort ==
    /\ phase \in {"answering", "judging"}
    /\ phase' = "aborted"
    /\ UNCHANGED <<withJudge, answers, scores, judgeFinished, artifact>>

Terminal == phase \in {"published", "aborted"}

Next ==
    \/ \E q \in Questions, a \in Arms : Answer(q, a) \/ Judge(q, a)
    \/ BeginJudging
    \/ Publish
    \/ Abort
    \/ Terminal /\ UNCHANGED vars

Spec == Init /\ [][Next]_vars /\ WF_vars(Next)

TypeOK ==
    /\ phase \in {"answering", "judging", "published", "aborted"}
    /\ withJudge \in BOOLEAN
    /\ answers \in [Cells -> AnswerResults]
    /\ scores \in [Cells -> JudgeResults]
    /\ judgeFinished \in Seq(Questions)
    /\ artifact \in [answerOrder : Seq(Questions), evaluationOrder : Seq(Questions),
                     pairedQuestions : [Treatments -> SUBSET Questions]]

ScoresRequireAnswers ==
    \A cell \in Cells :
        /\ (scores[cell] \in {"scored", "failed"}) => (answers[cell] = "answered")
        /\ (scores[cell] = "skipped") => (answers[cell] = "failed")

JudgingFollowsAnswering ==
    (phase = "judging" \/ \E cell \in Cells : scores[cell] # "pending")
    => (withJudge /\ AnswersFinished)

PublicationRequiresCompletedWork ==
    IF phase = "published"
    THEN AnswersFinished /\ (withJudge => ScoresFinished)
    ELSE artifact = EmptyArtifact

PublishedRowsFollowInput ==
    phase = "published" =>
        /\ artifact.answerOrder = InputOrder
        /\ artifact.evaluationOrder = (IF withJudge THEN InputOrder ELSE <<>>)

PublishedPairsUseCompleteCases ==
    phase = "published" =>
        \A a \in Treatments, q \in Questions :
            (q \in artifact.pairedQuestions[a])
            <=> (withJudge /\ ScoredFor(q, Baseline) /\ ScoredFor(q, a))

EventuallySettles == <>Terminal

=============================================================================
