(*
Copyright (C) 2026 Intel Corporation
SPDX-License-Identifier: Apache-2.0
*)

------------------------- MODULE ArtifactPublication -------------------------
CONSTANTS AtomicTarget, ProtectRejection
Writers == {"A", "B"}
VARIABLES steps, visible, lastPublished, rejection, lastRejection, lockOwner
vars == <<steps, visible, lastPublished, rejection, lastRejection, lockOwner>>

Init ==
    /\ steps = [w \in Writers |-> "ready"]
    /\ visible = "old" /\ lastPublished = "old"
    /\ rejection \in {"none", "old"}
    /\ lastRejection = rejection /\ lockOwner = "none"

Reject(w) ==
    /\ steps[w] = "ready"
    /\ lockOwner = "none"
    /\ steps' = [steps EXCEPT ![w] = "done"]
    /\ rejection' = w /\ lastRejection' = w
    /\ UNCHANGED <<visible, lastPublished, lockOwner>>

BeginValidWrite(w) ==
    /\ steps[w] = "ready"
    /\ IF ProtectRejection /\ rejection # "none"
       THEN /\ lockOwner = "none" /\ lockOwner' = w
       ELSE UNCHANGED lockOwner
    /\ steps' = [steps EXCEPT ![w] = "writing"]
    /\ visible' = IF AtomicTarget THEN visible ELSE "truncated"
    /\ UNCHANGED <<lastPublished, rejection, lastRejection>>

Publish(w) ==
    /\ steps[w] = "writing"
    /\ steps' = [steps EXCEPT ![w] = "published"]
    /\ visible' = w /\ lastPublished' = w
    /\ lastRejection' = IF ~ProtectRejection \/ lockOwner = w THEN "none" ELSE lastRejection
    /\ UNCHANGED <<rejection, lockOwner>>

FailWrite(w) ==
    /\ steps[w] = "writing"
    /\ steps' = [steps EXCEPT ![w] = "done"]
    /\ lockOwner' = IF lockOwner = w THEN "none" ELSE lockOwner
    /\ UNCHANGED <<visible, lastPublished, rejection, lastRejection>>

ClearRejected(w) ==
    /\ steps[w] = "published"
    /\ steps' = [steps EXCEPT ![w] = "done"]
    /\ rejection' = IF ~ProtectRejection \/ lockOwner = w THEN "none" ELSE rejection
    /\ lockOwner' = IF lockOwner = w THEN "none" ELSE lockOwner
    /\ UNCHANGED <<visible, lastPublished, lastRejection>>

Done == \A w \in Writers : steps[w] = "done"
Next ==
    \/ \E w \in Writers : Reject(w) \/ BeginValidWrite(w) \/ Publish(w)
                           \/ FailWrite(w) \/ ClearRejected(w)
    \/ Done /\ UNCHANGED vars
Spec == Init /\ [][Next]_vars

RenameIsAtomic == AtomicTarget => visible = lastPublished
ReaderAlwaysSeesWhole == visible = "old" \/ visible \in Writers
LatestRejectionSurvives ==
    lastRejection # "none" => rejection = lastRejection

=============================================================================
