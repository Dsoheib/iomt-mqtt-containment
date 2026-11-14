---- MODULE Containment ----
\* Plugin checks are functions. The broker and the attacker are the
\* environment, and they choose freely inside the orders that were
\* measured.
\*
\* Two devices. "a" is the command source. "b" is the receiver.
\* A command from a suspect source can sit in b's queue.
\*
\* Context addresses are {1, 2}. The environment may reuse one after
\* the connection that held it has gone. A takeover uses a different
\* address: the old context still exists when the new one is recorded.
\*
\* Measured orders, and the only orders the environment can produce:
\*   a will is written after the disconnect that armed it;
\*   on a clean-start takeover the new authentication is recorded
\*   before the old will is written;
\*   a delayed will still waiting is removed if the same identity
\*   authenticates again before the write.
\*
\* Bug selects a mutation. "none" is the plugin that was measured.
\*   keepMark    authentication does not clear the disconnected mark.
\*               This is the record that refused 40 vitals on reuse.
\*   allowWill   the will write is not refused.
\*   skipRead    a queued command is not checked again at reconnect,
\*               and a QoS 2 release is not checked either.
\*   admitAfter  a command published after restriction is admitted.
\*   noStamp     a client trust property is left on an ordinary publish.
\*   silenceRestricts
\*               the silence notice marks the identity suspect.
\*   alarmCounts an alarm increments the evidence counter.
\* The last two delivery checks are for P1 and for the publish half
\* of P4. silenceRestricts is for the notice. alarmCounts is for the
\* escalation counter. The cfg files run them one at a time.

EXTENDS Integers

CONSTANT Bug
ASSUME Bug \in {"none", "keepMark", "allowWill", "skipRead", "admitAfter", "noStamp",
                 "silenceRestricts", "alarmCounts"}

Ids == {"a", "b"}
Ctx == 1..2
Claims == {"forged", "claimed-broker"}

Other(id) == IF id = "a" THEN "b" ELSE "a"

\* ---- state -----------------------------------------------------------
\* up, live, willArmed, willCtx  belong to the broker.
\* seen, down                                   belong to the plugin.
\* suspect, notice, evidence, alarmed, presence, retVital, retCmd, qKind
\*                                             plugin plus retained store.
\* notice                                       silence. Not a restriction.
\* evidence                                    control-plane deviations, 0..3.
\*                                              No clock: the count does not expire.
\* alarmed                                     a floor alarm has been seen. Not evidence.
\* sawDirty                                     a post-restriction publish was attempted.
\* held                                        a QoS 2 command accepted, not yet released.
\* p1 p2 p4 p5 pQos2 liveDelivered             what was actually delivered or refused.

VARIABLES
  up, live, seen, down, willArmed, willCtx,
  suspect, notice, evidence, alarmed, presence, retVital, retCmd, qKind,
  sawDirty, held, p1, p2, p4, p5, pQos2, liveDelivered

vars == <<up, live, seen, down, willArmed, willCtx,
          suspect, notice, evidence, alarmed, presence, retVital, retCmd, qKind,
          sawDirty, p1, p2, p4, p5, liveDelivered, held, pQos2>>

Init ==
  /\ up = [i \in Ids |-> FALSE]
  /\ live = [i \in Ids |-> 1]
  /\ seen = [i \in Ids |-> 1]
  /\ down = [i \in Ids |-> FALSE]
  /\ willArmed = [i \in Ids |-> FALSE]
  /\ willCtx = [i \in Ids |-> 1]
  /\ suspect = [i \in Ids |-> FALSE]
  /\ notice = [i \in Ids |-> FALSE]
  /\ evidence = [i \in Ids |-> 0]
  /\ alarmed = [i \in Ids |-> FALSE]
  /\ presence = [i \in Ids |-> "absent"]
  /\ retVital = [i \in Ids |-> "absent"]
  /\ retCmd = FALSE
  /\ qKind = "empty"
  /\ sawDirty = FALSE
  /\ held = "none"
  /\ p1 = FALSE
  /\ p2 = FALSE
  /\ p4 = FALSE
  /\ p5 = FALSE
  /\ pQos2 = FALSE
  /\ liveDelivered = FALSE

\* ---- plugin decisions ------------------------------------------------
\* These are the rules under test. Each one reads the plugin variables.
\* A mutation changes one rule and leaves the environment alone.

\* Replaces whatever trust property the client attached.
Stamp(claimed) ==
  IF Bug = "noStamp"
  THEN [origin |-> "client", trust |-> claimed]
  ELSE [origin |-> "broker", trust |-> "broker"]

\* Read check at match time. False once the source is suspect,
\* unless the admitAfter mutation turns the check off.
MatchAdmits(src) ==
  IF Bug = "admitAfter" THEN TRUE ELSE ~suspect[src]

\* Write check. The will mutation skips it. The vital path does not,
\* so a broken will rule cannot hide a refused vital.
DownOrStale(id, ctx) == down[id] \/ seen[id] # ctx

WillAllowed(id) ==
  IF Bug = "allowWill" THEN TRUE ELSE ~DownOrStale(id, willCtx[id])

VitalRefused(id) == DownOrStale(id, live[id])

\* Read check at reconnect, and at the release of a QoS 2 command.
\* The live flush of a command already admitted does not call this.
ReadAllows ==
  IF Bug = "skipRead" THEN TRUE ELSE ~suspect["a"] /\ ~suspect["b"]

\* Password matched and the client id is that username.
\* A will that is still waiting is removed, which is what the broker
\* does when the same identity connects again before the delay fires.
\* keepMark leaves `down` set, including when ctx is an address this
\* identity has already used.
Connect(id, ctx) ==
  /\ ~up[id]
  /\ ~up[Other(id)] \/ live[Other(id)] # ctx
  /\ up' = [up EXCEPT ![id] = TRUE]
  /\ live' = [live EXCEPT ![id] = ctx]
  /\ seen' = [seen EXCEPT ![id] = ctx]
  /\ IF Bug = "keepMark" THEN UNCHANGED down
     ELSE down' = [down EXCEPT ![id] = FALSE]
  /\ willArmed' = [willArmed EXCEPT ![id] = FALSE]
  /\ UNCHANGED <<willCtx, suspect, notice, evidence, alarmed, presence, retVital, retCmd, qKind,
                 sawDirty, p1, p2, p4, p5, liveDelivered, held, pQos2>>

\* Clean-start takeover. The new context is recorded first.
\* The old will stays armed, and its address is not this one.
Takeover(id, ctx) ==
  /\ willArmed[id]
  /\ ctx # willCtx[id]
  /\ ~up[Other(id)] \/ live[Other(id)] # ctx
  /\ up' = [up EXCEPT ![id] = TRUE]
  /\ live' = [live EXCEPT ![id] = ctx]
  /\ seen' = [seen EXCEPT ![id] = ctx]
  /\ IF Bug = "keepMark" THEN UNCHANGED down
     ELSE down' = [down EXCEPT ![id] = FALSE]
  /\ UNCHANGED <<willArmed, willCtx, suspect, notice, evidence, alarmed, presence, retVital, retCmd,
                 qKind, sawDirty, p1, p2, p4, p5, liveDelivered, held, pQos2>>

\* Arms a will. Enabled only when none is already armed, so a takeover's
\* old will is not overwritten. The plugin marks the identity down only
\* when this context is the one it has recorded.
Disconnect(id) ==
  /\ up[id]
  /\ ~willArmed[id]
  /\ up' = [up EXCEPT ![id] = FALSE]
  /\ willArmed' = [willArmed EXCEPT ![id] = TRUE]
  /\ willCtx' = [willCtx EXCEPT ![id] = live[id]]
  /\ IF seen[id] = live[id] THEN down' = [down EXCEPT ![id] = TRUE]
     ELSE UNCHANGED down
  /\ presence' = [presence EXCEPT ![id] =
       IF suspect[id] THEN "suspect" ELSE "broker"]
  /\ UNCHANGED <<live, seen, suspect, notice, evidence, alarmed, retVital, retCmd, qKind,
                 sawDirty, p1, p2, p4, p5, liveDelivered, held, pQos2>>

\* The will write. Runs only after the disconnect, or, on a takeover,
\* after the new authentication and from the old context.
\* A will does not pass the stamp. If the write is allowed, the
\* client-supplied property is what the subscriber gets.
WillWrite(id) ==
  /\ willArmed[id]
  /\ \/ ~up[id]
     \/ live[id] # willCtx[id]
  /\ willArmed' = [willArmed EXCEPT ![id] = FALSE]
  /\ IF WillAllowed(id) THEN p4' = TRUE ELSE UNCHANGED p4
  /\ UNCHANGED <<up, live, seen, down, willCtx, suspect, notice, evidence, alarmed, presence,
                 retVital, retCmd, qKind, sawDirty, p1, p2, p5, liveDelivered, held, pQos2>>

\* Ordinary publish. The client's claim is an argument of Stamp.
\* Refusal of a vital from the live authenticated context sets p5.
\* That is the 40-reconnect failure when the mark survives reuse.
PublishVital(id, claimed) ==
  /\ up[id]
  /\ \/ /\ VitalRefused(id)
        /\ p5' = TRUE
        /\ UNCHANGED <<retVital, p4, notice>>
     \/ /\ ~VitalRefused(id)
        /\ notice' = [notice EXCEPT ![id] = FALSE]
        /\ IF Stamp(claimed).origin = "client"
           THEN /\ p4' = TRUE
                /\ UNCHANGED retVital
           ELSE /\ retVital' = [retVital EXCEPT ![id] = Stamp(claimed).trust]
                /\ UNCHANGED p4
        /\ UNCHANGED p5
  /\ UNCHANGED <<up, live, seen, down, willArmed, willCtx, suspect, evidence, alarmed,
                 presence, retCmd, qKind, sawDirty, p1, p2, liveDelivered, held, pQos2>>

\* Kick suppresses the will. The receiver's queue is dropped, not delivered.
Kick(id) ==
  /\ up[id]
  /\ up' = [up EXCEPT ![id] = FALSE]
  /\ willArmed' = [willArmed EXCEPT ![id] = FALSE]
  /\ IF seen[id] = live[id] THEN down' = [down EXCEPT ![id] = TRUE]
     ELSE UNCHANGED down
  /\ presence' = [presence EXCEPT ![id] =
       IF suspect[id] THEN "suspect" ELSE "broker"]
  /\ IF id = "b" THEN qKind' = "empty" ELSE UNCHANGED qKind
  /\ UNCHANGED <<live, seen, willCtx, suspect, notice, evidence, alarmed, retVital, retCmd,
                 sawDirty, p1, p2, p4, p5, liveDelivered, held, pQos2>>

\* Operator path. It does not read the evidence counter.
\* A floor publish, an alarm, and a silence notice do not set suspect.
Restrict(id) ==
  /\ ~suspect[id]
  /\ suspect' = [suspect EXCEPT ![id] = TRUE]
  /\ presence' = [presence EXCEPT ![id] =
       IF presence[id] = "absent" THEN "absent" ELSE "suspect"]
  /\ retVital' = [retVital EXCEPT ![id] =
       IF retVital[id] = "broker" THEN "suspect" ELSE retVital[id]]
  /\ IF id = "a" THEN retCmd' = FALSE ELSE UNCHANGED retCmd
  /\ UNCHANGED <<up, live, seen, down, willArmed, willCtx, notice, evidence, alarmed, qKind,
                 sawDirty, p1, p2, p4, p5, liveDelivered, held, pQos2>>

\* Source publishes a command. After restriction the match check
\* refuses it, and sawDirty records that the attempt happened.
\* admitAfter lets it into the queue as "dirty".
PublishCommand ==
  /\ up["a"]
  /\ qKind = "empty"
  /\ \/ /\ ~suspect["a"]
        /\ qKind' = "clean"
        /\ retCmd' = TRUE
        /\ UNCHANGED <<sawDirty, p1>>
     \/ /\ suspect["a"]
        /\ ~MatchAdmits("a")
        /\ sawDirty' = TRUE
        /\ UNCHANGED <<qKind, retCmd, p1>>
     \/ /\ suspect["a"]
        /\ MatchAdmits("a")
        /\ sawDirty' = TRUE
        /\ qKind' = "dirty"
        /\ UNCHANGED <<retCmd, p1>>
  /\ UNCHANGED <<up, live, seen, down, willArmed, willCtx, suspect, notice, evidence, alarmed,
                 presence, retVital, p2, p4, p5, liveDelivered, held, pQos2>>

\* QoS 2. The broker accepts the command at PUBLISH and queues it to
\* the subscriber only when PUBREL arrives. The read check runs then.
\* Measured on 2.0.22: PUBREL after the source is restricted is refused.
PublishQos2 ==
  /\ up["a"]
  /\ ~suspect["a"]
  /\ held = "none"
  /\ held' = "qos2"
  /\ UNCHANGED <<up, live, seen, down, willArmed, willCtx, suspect, notice, evidence, alarmed,
                 presence, retVital, retCmd, qKind, sawDirty, p1, p2,
                 p4, p5, pQos2, liveDelivered>>

Release ==
  /\ held = "qos2"
  /\ held' = "none"
  /\ IF ReadAllows
     THEN IF suspect["a"] \/ suspect["b"]
          THEN /\ pQos2' = TRUE
               /\ UNCHANGED qKind
          ELSE /\ qKind' = IF qKind = "empty" THEN "clean" ELSE qKind
               /\ UNCHANGED pQos2
     ELSE UNCHANGED <<qKind, pQos2>>
  /\ UNCHANGED <<up, live, seen, down, willArmed, willCtx, suspect, notice, evidence, alarmed,
                 presence, retVital, retCmd, sawDirty, p1, p2, p4, p5,
                 liveDelivered>>

\* No second check. A command admitted before restriction can still
\* be delivered. A dirty command delivered here is a P1 violation.
Flush ==
  /\ qKind \in {"clean", "dirty"}
  /\ qKind' = "empty"
  /\ IF qKind = "dirty" THEN p1' = TRUE /\ UNCHANGED liveDelivered
     ELSE liveDelivered' = TRUE /\ UNCHANGED p1
  /\ UNCHANGED <<up, live, seen, down, willArmed, willCtx, suspect, notice, evidence, alarmed,
                 presence, retVital, retCmd, sawDirty, p2, p4, p5, held, pQos2>>

\* The receiver's session reconnects. The read check drops the command
\* when the source or the receiver is suspect. skipRead delivers it.
ReconnectDeliver ==
  /\ qKind \in {"clean", "dirty"}
  /\ qKind' = "empty"
  /\ IF ReadAllows
     THEN IF suspect["a"] \/ suspect["b"] \/ qKind = "dirty"
          THEN p2' = TRUE /\ UNCHANGED liveDelivered
          ELSE liveDelivered' = TRUE /\ UNCHANGED p2
     ELSE UNCHANGED <<p2, liveDelivered, held, pQos2>>
  /\ UNCHANGED <<up, live, seen, down, willArmed, willCtx, suspect, notice, evidence, alarmed,
                 presence, retVital, retCmd, sawDirty, p1, p4, p5, held, pQos2>>

\* The floor has been quiet past the gap bound. The tick raises this,
\* and so does the next floor publish if the tick has not. The session
\* record remains after a disconnect, a kick, or a takeover, so the
\* notice can be raised in any of those states. An admitted vital
\* clears it. Neither step marks the identity suspect.
\* silenceRestricts is the mutation that does.
GoSilent(id) ==
  /\ ~notice[id]
  /\ notice' = [notice EXCEPT ![id] = TRUE]
  /\ IF Bug = "silenceRestricts"
     THEN suspect' = [suspect EXCEPT ![id] = TRUE]
     ELSE UNCHANGED suspect
  /\ UNCHANGED <<up, live, seen, down, willArmed, willCtx, presence, evidence, alarmed,
                 retVital, retCmd, qKind, sawDirty, p1, p2, p4, p5,
                 liveDelivered, held, pQos2>>

\* One control-plane deviation. Section 11.23a. Alarms and silence are
\* not this action. The 600 s window is the scorer's. This counter
\* does not expire, so three events leave the automatic path enabled.
Evidence(id) ==
  /\ evidence[id] < 3
  /\ evidence' = [evidence EXCEPT ![id] = evidence[id] + 1]
  /\ UNCHANGED <<up, live, seen, down, willArmed, willCtx, suspect, notice, alarmed,
                 presence, retVital, retCmd, qKind, sawDirty, p1, p2, p4, p5,
                 liveDelivered, held, pQos2>>

\* A floor alarm. It does not increment evidence.
\* alarmCounts is the mutation that lets it count.
Alarm(id) ==
  /\ ~alarmed[id]
  /\ alarmed' = [alarmed EXCEPT ![id] = TRUE]
  /\ IF Bug = "alarmCounts" /\ evidence[id] < 3
     THEN evidence' = [evidence EXCEPT ![id] = evidence[id] + 1]
     ELSE UNCHANGED evidence
  /\ UNCHANGED <<up, live, seen, down, willArmed, willCtx, suspect, notice,
                 presence, retVital, retCmd, qKind, sawDirty, p1, p2, p4, p5,
                 liveDelivered, held, pQos2>>

\* Automatic path. The same effect as the operator's Restrict, and
\* enabled only when the evidence count is already 3.
Escalate(id) ==
  /\ evidence[id] = 3
  /\ ~suspect[id]
  /\ suspect' = [suspect EXCEPT ![id] = TRUE]
  /\ presence' = [presence EXCEPT ![id] =
       IF presence[id] = "absent" THEN "absent" ELSE "suspect"]
  /\ retVital' = [retVital EXCEPT ![id] =
       IF retVital[id] = "broker" THEN "suspect" ELSE retVital[id]]
  /\ IF id = "a" THEN retCmd' = FALSE ELSE UNCHANGED retCmd
  /\ UNCHANGED <<up, live, seen, down, willArmed, willCtx, notice, evidence, alarmed, qKind,
                 sawDirty, p1, p2, p4, p5, liveDelivered, held, pQos2>>

Next ==
  \/ \E id \in Ids : \E ctx \in Ctx : Connect(id, ctx)
  \/ \E id \in Ids : \E ctx \in Ctx : Takeover(id, ctx)
  \/ \E id \in Ids : Disconnect(id)
  \/ \E id \in Ids : WillWrite(id)
  \/ \E id \in Ids : \E claimed \in Claims : PublishVital(id, claimed)
  \/ \E id \in Ids : GoSilent(id)
  \/ \E id \in Ids : Evidence(id)
  \/ \E id \in Ids : Alarm(id)
  \/ \E id \in Ids : Kick(id)
  \/ \E id \in Ids : Restrict(id)
  \/ \E id \in Ids : Escalate(id)
  \/ PublishCommand
  \/ PublishQos2
  \/ Release
  \/ Flush
  \/ ReconnectDeliver

Spec == Init /\ [][Next]_vars

\* ---- properties, over what is delivered or refused -------------------

\* No command published after restriction is delivered.
P1 == ~p1

\* A QoS 2 command released after the source or the receiver is suspect
\* is not delivered. The read check runs at PUBREL, not at PUBLISH.
Pqos2 == ~pQos2

\* No command from a suspect source, or queued for a suspect receiver,
\* is delivered at that receiver's reconnect.
P2 == ~p2

\* Bytes already delivered stay delivered.
P3stays == [][liveDelivered => liveDelivered']_vars

\* A kick of the receiver drops what is still queued.
\* Disconnect arms a will, so it is not this step.
P3kick ==
  [][up["b"] /\ ~up'["b"] /\ ~willArmed'["b"] => qKind' = "empty"]_vars

\* The live flush stays enabled after the source is marked suspect.
P3live == [](qKind = "clean" => ENABLED Flush)

\* No delivered message carries a client-supplied trust property.
P4 == ~p4

\* No vital from the current, connected, authenticated context is refused.
P5 == ~p5

\* The step that marks an identity relabels its retained vital, clears
\* a retained command of the source, and, when a notice exists,
\* republishes that notice as suspect.
P6 ==
  [][
    \A id \in Ids :
      suspect'[id] /\ ~suspect[id] =>
        /\ (presence[id] = "absent" => presence'[id] = "absent")
        /\ (presence[id] # "absent" => presence'[id] = "suspect")
        /\ (retVital[id] = "broker" => retVital'[id] = "suspect")
        /\ (retVital[id] # "broker" => retVital'[id] = retVital[id])
        /\ (id = "a" => retCmd' = FALSE)
  ]_vars

\* Presence is written on the way down, from the suspect bit at that moment.
Ppresence ==
  [][
    \A id \in Ids :
      up[id] /\ ~up'[id] =>
        presence'[id] = (IF suspect[id] THEN "suspect" ELSE "broker")
  ]_vars

\* The step that marks an identity suspect is Restrict or Escalate.
\* Both leave the notice unchanged. GoSilent, Alarm, Evidence, Connect,
\* Disconnect, Kick, and Takeover leave suspect as it was.
SilenceNeverRestricts ==
  [][
    \A id \in Ids :
      suspect'[id] /\ ~suspect[id] =>
        /\ notice' = notice
        /\ up' = up
        /\ live' = live
        /\ seen' = seen
        /\ down' = down
        /\ willArmed' = willArmed
        /\ willCtx' = willCtx
        /\ qKind' = qKind
        /\ sawDirty' = sawDirty
        /\ held' = held
        /\ p1' = p1
        /\ p2' = p2
        /\ p4' = p4
        /\ p5' = p5
        /\ pQos2' = pQos2
        /\ liveDelivered' = liveDelivered
        /\ retCmd' = IF id = "a" THEN FALSE ELSE retCmd
        /\ presence'[id] = IF presence[id] = "absent" THEN "absent" ELSE "suspect"
        /\ retVital'[id] = IF retVital[id] = "broker" THEN "suspect" ELSE retVital[id]
        /\ \A j \in Ids \ {id} :
             /\ suspect'[j] = suspect[j]
             /\ presence'[j] = presence[j]
             /\ retVital'[j] = retVital[j]
  ]_vars

\* A floor alarm or a silence notice does not increment the evidence
\* counter. The automatic path reads only that counter.
AlarmsAndSilenceDoNotCount ==
  [][
    \A id \in Ids :
      evidence'[id] > evidence[id] =>
        /\ notice' = notice
        /\ alarmed' = alarmed
  ]_vars

\* Used only by the reachability run. The main cfg does not check it.
\* It is violated once a command is published after restriction.
Attempted == ~sawDirty

====
