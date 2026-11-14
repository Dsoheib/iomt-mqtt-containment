---- MODULE Silence ----
\* Silence is a clinical notice. Raising it does not mark an identity
\* suspect and does not restrict. Section 11.17.
\*
\* Bug = silenceRestricts is the mutation that lets the notice restrict.
\* TLC must catch it. This file is not the 57248-state run, and running
\* it does not replace that count.

EXTENDS Integers

CONSTANT Bug
ASSUME Bug \in {"none", "silenceRestricts"}

VARIABLES notice, suspect

vars == <<notice, suspect>>

Init ==
  /\ notice = FALSE
  /\ suspect = FALSE

\* A later floor publish clears the notice. It does not restrict.
Publish ==
  /\ notice' = FALSE
  /\ UNCHANGED suspect

\* The wait for the next floor publish has passed the threshold.
\* The measured rule only raises the notice.
GoSilent ==
  /\ ~notice
  /\ notice' = TRUE
  /\ IF Bug = "silenceRestricts"
     THEN suspect' = TRUE
     ELSE UNCHANGED suspect

\* The operator can still restrict. That step is not silence.
Restrict ==
  /\ ~suspect
  /\ suspect' = TRUE
  /\ UNCHANGED notice

Next ==
  \/ Publish
  \/ GoSilent
  \/ Restrict

Spec == Init /\ [][Next]_vars

\* The step that raises the notice leaves suspect unchanged.
SilenceNeverRestricts ==
  [][(notice' /\ ~notice) => suspect' = suspect]_vars

====
