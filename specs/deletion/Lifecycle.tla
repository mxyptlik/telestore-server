----------------------------- MODULE Lifecycle -----------------------------
(***************************************************************************)
(* Trash, restore, purge and extra copies of stored files.                 *)
(*                                                                         *)
(* Models core/recovery.py (soft_delete, restore, purge, remove_replica,   *)
(* copy_to) and, with Split = TRUE, files/parts/lifecycle.py plus the      *)
(* orphan queue in files/parts/pipeline.py. Rules: INV-DEL-001 and         *)
(* INV-DEL-002.                                                            *)
(*                                                                         *)
(* Every operation is a little process: it takes the file's operation lock *)
(* (operation_token), talks to Telegram one request at a time without a    *)
(* database transaction, and writes its result. Other operations, the      *)
(* clock and Telegram move in between.                                     *)
(*                                                                         *)
(* A Telegram delete can be confirmed, or time out. After a timeout the    *)
(* caller gives up and drops the lock, but the request may still be        *)
(* carried out later (LandDelete): its outcome is unknown.                 *)
(*                                                                         *)
(* A crash leaves the lock held by nobody until an operator inspects the   *)
(* file and unlocks it (manage.py recovery unlock).                        *)
(*                                                                         *)
(* A split file is modelled as one part: every part goes through the same  *)
(* steps, and purge handles all of them in one transaction.                *)
(***************************************************************************)
EXTENDS Naturals, FiniteSets

CONSTANTS
    File,
    MaxMsg,             \* Telegram message ids are 1..MaxMsg, never reused
    MaxCrashes,
    MaxLosses,          \* messages Telegram may lose by itself
    MaxTimeouts,        \* provider requests that may time out
    Split,              \* TRUE: files stored in parts (purge marks first, deletes from a queue)
    SharedPrimary,      \* TRUE: all files point at one message (what dedup would create)
    UseLock,            \* FALSE: operations ignore the operation lock
    ChecksReferences,   \* FALSE: purge skips the "does another file use it" check
    SettleBeforeRestore \* FALSE: a restore may follow a timed-out purge at once (finding D-2)

ASSUME /\ MaxMsg \in Nat /\ MaxCrashes \in Nat /\ MaxLosses \in Nat /\ MaxTimeouts \in Nat
       /\ {Split, SharedPrimary, UseLock, ChecksReferences, SettleBeforeRestore} \subseteq BOOLEAN

Msg == 1..MaxMsg
None == 0
OpName == {"restore", "purge", "remove", "backup"}
IdleOp == [op |-> "none", pc |-> "idle"]

VARIABLES
    tg,         \* messages that exist in Telegram
    used,       \* message ids handed out so far (1..used)
    pending,    \* [m, f]: a timed-out delete of m, sent for file f, that may still happen
    queue,      \* [m, f]: PartOrphan rows waiting for the sweeper (Split only)
    state,      \* [File -> "live" | "trashed" | "purged"]
    late,       \* [File -> BOOLEAN]: trashed and past recoverable_until
    prim,       \* [File -> Msg]: the primary message
    rep,        \* [File -> Msg or None]: the copy in the backup channel
    repSt,      \* "none" | "copying" | "uncertain" | "verified" | "deleting" (suppressed) |
                \* "removed" (suppressed) | "deleted" (by a purge)
    primSt,     \* "ok" | "copying" | "uncertain": a replacement primary being sent
    tried,      \* [File -> BOOLEAN]: a purge gave up and its last request may be undecided
    proc,       \* operations in progress: [File -> SUBSET of running operations]
    lock,       \* "free" | "held" | "stale" (its process died)
    crashes, losses, timeouts,
    wrong,      \* history: a TeleStore delete removed a message something still needed
    unlucky     \* history: Telegram itself lost the last usable copy of the file

vars == <<tg, used, pending, queue, state, late, prim, rep, repSt, primSt, tried, proc, lock,
          crashes, losses, timeouts, wrong, unlucky>>
rows == <<state, late, prim, rep, repSt, primSt, tried>>
env  == <<crashes, losses, timeouts, unlucky>>

TypeOK ==
    /\ tg \subseteq 1..used /\ used \in 0..MaxMsg
    /\ pending \subseteq [m : Msg, f : File] /\ queue \subseteq [m : Msg, f : File]
    /\ state \in [File -> {"live", "trashed", "purged"}] /\ late \in [File -> BOOLEAN]
    /\ prim \in [File -> Msg] /\ rep \in [File -> Msg \cup {None}]
    /\ repSt \in [File -> {"none", "copying", "uncertain", "verified", "deleting", "removed", "deleted"}]
    /\ primSt \in [File -> {"ok", "copying", "uncertain"}] /\ tried \in [File -> BOOLEAN]
    /\ \A f \in File : \A o \in proc[f] : o.op \in OpName
    /\ lock \in [File -> {"free", "held", "stale"}]
    /\ wrong \in BOOLEAN /\ unlucky \in [File -> BOOLEAN]

Init ==
    /\ prim \in [File -> Msg]
    /\ IF SharedPrimary THEN \A f \in File : prim[f] = 1
       ELSE /\ \A f, g \in File : f # g => prim[f] # prim[g]
            /\ \A f \in File : prim[f] <= Cardinality(File)
    /\ used = IF SharedPrimary THEN 1 ELSE Cardinality(File)
    /\ tg = 1..used /\ pending = {} /\ queue = {}
    /\ state = [f \in File |-> "live"] /\ late = [f \in File |-> FALSE]
    /\ rep = [f \in File |-> None] /\ repSt = [f \in File |-> "none"]
    /\ primSt = [f \in File |-> "ok"] /\ tried = [f \in File |-> FALSE]
    /\ proc = [f \in File |-> {}] /\ lock = [f \in File |-> "free"]
    /\ crashes = 0 /\ losses = 0 /\ timeouts = 0
    /\ wrong = FALSE /\ unlucky = [f \in File |-> FALSE]

-----------------------------------------------------------------------------
(* Who needs a message *)

\* Copies a restore or download can use: never one that is suppressed or being removed.
Copies(f) == {prim[f]} \cup (IF repSt[f] = "verified" THEN {rep[f]} ELSE {})
Usable(f) == Copies(f) \cap tg

\* A delete sent for file `for` removes something recoverable: another file that is
\* not purged uses m, or the file itself is live or still inside its recovery window.
StillNeeded(m, for) ==
    \E f \in File : /\ m \in Copies(f)
                    /\ \/ state[f] = "live"
                       \/ state[f] = "trashed" /\ (f # for \/ ~late[f])

\* pipeline.message_references(): rows of other files that are not purged.
ReferencedByOthers(m, f) ==
    \E g \in File \ {f} : state[g] # "purged" /\ (m = prim[g] \/ (m = rep[g] /\ repSt[g] \notin {"deleting", "removed", "deleted"}))

-----------------------------------------------------------------------------
(* The operation lock: core.recovery.exclusive() *)

CanStart(f) == IF UseLock THEN lock[f] = "free" ELSE Cardinality(proc[f]) < 2
Start(f, op, pc) ==
    /\ proc' = [proc EXCEPT ![f] = @ \cup {[op |-> op, pc |-> pc]}]
    /\ lock' = [lock EXCEPT ![f] = "held"]
Step(f, o, pc) == proc' = [proc EXCEPT ![f] = (@ \ {o}) \cup {[o EXCEPT !.pc = pc]}] /\ UNCHANGED lock
End(f, o) ==
    /\ proc' = [proc EXCEPT ![f] = @ \ {o}]
    /\ lock' = [lock EXCEPT ![f] = IF proc[f] = {o} THEN "free" ELSE "held"]
Is(o, op, pc) == o.op = op /\ o.pc = pc

-----------------------------------------------------------------------------
(* Telegram *)

\* The delete of m, sent for file f, is carried out.
Remove(m, f) == tg' = tg \ {m} /\ wrong' = (wrong \/ (m \in tg /\ StillNeeded(m, f)))

TimeOut == timeouts < MaxTimeouts /\ timeouts' = timeouts + 1 /\ UNCHANGED <<crashes, losses, unlucky>>

\* A timed-out delete: the request is lost, or will be carried out some time later.
DeleteTimesOut(m, f) ==
    /\ TimeOut
    /\ \/ UNCHANGED pending
       \/ pending' = pending \cup {[m |-> m, f |-> f]}
    /\ UNCHANGED <<tg, wrong>>

LandDelete ==
    \E d \in pending :
        /\ Remove(d.m, d.f) /\ pending' = pending \ {d}
        /\ UNCHANGED <<used, queue, rows, proc, lock, env>>

ProviderLoses(m) ==
    /\ losses < MaxLosses /\ m \in tg
    /\ tg' = tg \ {m} /\ losses' = losses + 1
    \* TeleStore is not to blame when the last usable copy goes, or when the
    \* survivor vanishes between a removal's check and its next step.
    /\ unlucky' = [f \in File |-> unlucky[f] \/ (m \in Copies(f) /\
            (Usable(f) = {m} \/ \E o \in proc[f] : Is(o, "remove", "mark")))]
    /\ UNCHANGED <<used, pending, queue, rows, proc, lock, crashes, timeouts, wrong>>

-----------------------------------------------------------------------------
(* Trash and time *)

SoftDelete(f) ==
    /\ CanStart(f) /\ state[f] = "live"
    /\ state' = [state EXCEPT ![f] = "trashed"] /\ late' = [late EXCEPT ![f] = FALSE]
    /\ UNCHANGED <<tg, used, pending, queue, prim, rep, repSt, primSt, tried, proc, lock, env, wrong>>

DeadlinePasses(f) ==
    /\ state[f] = "trashed" /\ ~late[f] /\ late' = [late EXCEPT ![f] = TRUE]
    /\ UNCHANGED <<tg, used, pending, queue, state, prim, rep, repSt, primSt, tried, proc, lock, env, wrong>>

\* PURGE_SETTLE_SECONDS after a purge gave up, its last request is decided.
PurgeSettles(f) ==
    /\ tried[f] /\ \A d \in pending : d.f # f
    /\ tried' = [tried EXCEPT ![f] = FALSE]
    /\ UNCHANGED <<tg, used, pending, queue, state, late, prim, rep, repSt, primSt, proc, lock, env, wrong>>

-----------------------------------------------------------------------------
(* Restore: the owner before the deadline, staff at any time before the purge *)

StartRestore(f) ==
    /\ CanStart(f) /\ state[f] = "trashed"
    /\ SettleBeforeRestore => ~tried[f]
    /\ Start(f, "restore", "inspect")
    /\ UNCHANGED <<tg, used, pending, queue, rows, env, wrong>>

\* Only confirmed absence allows a replacement; without a usable copy nothing changes.
RestoreInspect(f, o) ==
    /\ Is(o, "restore", "inspect")
    /\ \/ prim[f] \in tg /\ Step(f, o, "commit") /\ UNCHANGED primSt
       \/ /\ prim[f] \notin tg /\ Usable(f) # {} /\ primSt[f] = "ok" /\ used < MaxMsg
          /\ Step(f, o, "forward")
          /\ primSt' = [primSt EXCEPT ![f] = IF Split THEN "ok" ELSE "copying"]
       \/ /\ prim[f] \notin tg /\ (Usable(f) = {} \/ primSt[f] # "ok" \/ used = MaxMsg)
          /\ End(f, o) /\ UNCHANGED primSt
    /\ UNCHANGED <<tg, used, pending, queue, state, late, prim, rep, repSt, tried, env, wrong>>

RestoreForward(f, o) ==
    /\ Is(o, "restore", "forward")
    /\ \/ /\ Usable(f) # {} /\ used < MaxMsg
          /\ used' = used + 1 /\ tg' = tg \cup {used + 1}
          /\ prim' = [prim EXCEPT ![f] = used + 1] /\ primSt' = [primSt EXCEPT ![f] = "ok"]
          /\ Step(f, o, "commit") /\ UNCHANGED env
       \/ \* The copy may or may not have been sent; one-message files wait for an operator.
          /\ TimeOut /\ End(f, o)
          /\ primSt' = [primSt EXCEPT ![f] = IF Split THEN "ok" ELSE "uncertain"]
          /\ UNCHANGED <<tg, used, prim>>
       \/ \* The source vanished in between: Telegram refuses.
          /\ Usable(f) = {} /\ End(f, o)
          /\ primSt' = [primSt EXCEPT ![f] = IF Split THEN "ok" ELSE "uncertain"]
          /\ UNCHANGED <<tg, used, prim, env>>
    /\ UNCHANGED <<pending, queue, state, late, rep, repSt, tried, wrong>>

RestoreCommit(f, o) ==
    /\ Is(o, "restore", "commit") /\ End(f, o)
    /\ state' = [state EXCEPT ![f] = "live"] /\ late' = [late EXCEPT ![f] = FALSE]
    /\ UNCHANGED <<tg, used, pending, queue, prim, rep, repSt, primSt, tried, env, wrong>>

-----------------------------------------------------------------------------
(* Purge *)

StartPurge(f) ==
    /\ CanStart(f) /\ state[f] = "trashed" /\ late[f]
    /\ repSt[f] \notin {"copying", "uncertain"} /\ primSt[f] = "ok"
    /\ Start(f, "purge", "check")
    /\ UNCHANGED <<tg, used, pending, queue, rows, env, wrong>>

HasReplica(f) == rep[f] # None /\ repSt[f] \notin {"removed", "deleted"}

\* One-message files: refuse when another file uses a message, then delete the
\* copy, then the primary, then record purged_at.
PurgeCheck(f, o) ==
    /\ ~Split /\ Is(o, "purge", "check")
    /\ IF ChecksReferences /\ (ReferencedByOthers(prim[f], f) \/ (HasReplica(f) /\ ReferencedByOthers(rep[f], f)))
       THEN End(f, o)
       ELSE Step(f, o, IF HasReplica(f) THEN "replica" ELSE "primary")
    /\ UNCHANGED <<tg, used, pending, queue, rows, env, wrong>>

PurgeReplica(f, o) ==
    /\ Is(o, "purge", "replica")
    /\ \/ /\ Remove(rep[f], f) /\ repSt' = [repSt EXCEPT ![f] = "deleted"]
          /\ Step(f, o, "primary") /\ UNCHANGED <<pending, tried, env>>
       \/ /\ DeleteTimesOut(rep[f], f) /\ End(f, o)
          /\ tried' = [tried EXCEPT ![f] = TRUE] /\ UNCHANGED repSt
    /\ UNCHANGED <<used, queue, state, late, prim, rep, primSt>>

PurgePrimary(f, o) ==
    /\ Is(o, "purge", "primary")
    /\ \/ /\ Remove(prim[f], f) /\ Step(f, o, "commit") /\ UNCHANGED <<pending, tried, env>>
       \/ /\ DeleteTimesOut(prim[f], f) /\ End(f, o) /\ tried' = [tried EXCEPT ![f] = TRUE]
    /\ UNCHANGED <<used, queue, state, late, prim, rep, repSt, primSt>>

PurgeCommit(f, o) ==
    /\ Is(o, "purge", "commit") /\ End(f, o)
    /\ state' = [state EXCEPT ![f] = "purged"]
    /\ UNCHANGED <<tg, used, pending, queue, late, prim, rep, repSt, primSt, tried, env, wrong>>

\* Split files: one transaction records the purge and queues every message.
PurgeMarkAndQueue(f, o) ==
    /\ Split /\ Is(o, "purge", "check") /\ End(f, o)
    /\ state' = [state EXCEPT ![f] = "purged"]
    /\ queue' = queue \cup {[m |-> prim[f], f |-> f]}
                      \cup (IF HasReplica(f) THEN {[m |-> rep[f], f |-> f]} ELSE {})
    /\ UNCHANGED <<tg, used, pending, late, prim, rep, repSt, primSt, tried, env, wrong>>

\* delete_orphan(): check references, delete, confirm; anything unclear stays queued.
SweepOrphan ==
    \E q \in queue :
        /\ \/ /\ ChecksReferences /\ (ReferencedByOthers(q.m, q.f) \/ (state[q.f] # "purged" /\ q.m \in Copies(q.f)))
              /\ queue' = queue \ {q} /\ UNCHANGED <<tg, pending, wrong, env>>
           \/ /\ ~(ChecksReferences /\ (ReferencedByOthers(q.m, q.f) \/ (state[q.f] # "purged" /\ q.m \in Copies(q.f))))
              /\ \/ Remove(q.m, q.f) /\ queue' = queue \ {q} /\ UNCHANGED <<pending, env>>
                 \/ DeleteTimesOut(q.m, q.f) /\ UNCHANGED queue
        /\ UNCHANGED <<used, rows, proc, lock>>

-----------------------------------------------------------------------------
(* Extra copies: backup and remove_replica *)

StartBackup(f) ==
    /\ CanStart(f) /\ state[f] = "live" /\ used < MaxMsg /\ prim[f] \in tg
    /\ repSt[f] \in {"none", "deleted"} \/ (repSt[f] = "verified" /\ rep[f] \notin tg)
    /\ Start(f, "backup", "forward") /\ repSt' = [repSt EXCEPT ![f] = "copying"]
    /\ rep' = [rep EXCEPT ![f] = None]
    /\ UNCHANGED <<tg, used, pending, queue, state, late, prim, primSt, tried, env, wrong>>

BackupForward(f, o) ==
    /\ Is(o, "backup", "forward") /\ End(f, o)
    /\ \/ /\ prim[f] \in tg /\ used < MaxMsg /\ used' = used + 1 /\ tg' = tg \cup {used + 1}
          /\ rep' = [rep EXCEPT ![f] = used + 1] /\ repSt' = [repSt EXCEPT ![f] = "verified"]
          /\ UNCHANGED env
       \/ /\ TimeOut /\ repSt' = [repSt EXCEPT ![f] = "uncertain"] /\ UNCHANGED <<tg, used, rep>>
       \/ /\ prim[f] \notin tg \/ used = MaxMsg
          /\ repSt' = [repSt EXCEPT ![f] = "uncertain"] /\ UNCHANGED <<tg, used, rep, env>>
    /\ UNCHANGED <<pending, queue, state, late, prim, primSt, tried, wrong>>

\* The owner removes the copy; a verified survivor elsewhere is required.
StartRemove(f) ==
    /\ CanStart(f) /\ state[f] # "purged" /\ rep[f] # None /\ repSt[f] \in {"verified", "deleting"}
    /\ prim[f] \in tg
    /\ Start(f, "remove", "mark")
    /\ UNCHANGED <<tg, used, pending, queue, rows, env, wrong>>

\* Suppression is stored before the delete, so no restore ever relies on this copy.
RemoveMark(f, o) ==
    /\ Is(o, "remove", "mark") /\ repSt' = [repSt EXCEPT ![f] = "deleting"]
    /\ IF ChecksReferences /\ ReferencedByOthers(rep[f], f) THEN End(f, o) ELSE Step(f, o, "delete")
    /\ UNCHANGED <<tg, used, pending, queue, state, late, prim, rep, primSt, tried, env, wrong>>

RemoveDelete(f, o) ==
    /\ Is(o, "remove", "delete") /\ End(f, o)
    /\ \/ /\ Remove(rep[f], f) /\ repSt' = [repSt EXCEPT ![f] = "removed"] /\ UNCHANGED <<pending, env>>
       \/ DeleteTimesOut(rep[f], f) /\ UNCHANGED repSt
    /\ UNCHANGED <<used, queue, state, late, prim, rep, primSt, tried>>

-----------------------------------------------------------------------------
(* Crashes and the operator *)

\* The process dies: its request to Telegram may already be on the way.
Crash(f, o) ==
    /\ UseLock /\ crashes < MaxCrashes /\ crashes' = crashes + 1
    /\ proc' = [proc EXCEPT ![f] = {}] /\ lock' = [lock EXCEPT ![f] = "stale"]
    /\ LET sent == CASE Is(o, "purge", "primary") -> {[m |-> prim[f], f |-> f]}
                     [] Is(o, "purge", "replica") \/ Is(o, "remove", "delete") -> {[m |-> rep[f], f |-> f]}
                     [] OTHER -> {}
       IN pending' = pending \/ pending' = pending \cup sent
    /\ tried' = [tried EXCEPT ![f] = @ \/ o.op = "purge"]
    /\ UNCHANGED <<tg, used, queue, state, late, prim, rep, repSt, primSt, losses, timeouts, unlucky, wrong>>

OperatorUnlock(f) ==
    /\ lock[f] = "stale" /\ lock' = [lock EXCEPT ![f] = "free"]
    /\ UNCHANGED <<tg, used, pending, queue, rows, proc, env, wrong>>

\* manage.py recovery reconcile, after the operator established what was sent.
OperatorReconcile(f) ==
    /\ CanStart(f)
    /\ \/ /\ repSt[f] \in {"copying", "uncertain"} /\ repSt' = [repSt EXCEPT ![f] = "none"]
          /\ rep' = [rep EXCEPT ![f] = None] /\ UNCHANGED primSt
       \/ primSt[f] # "ok" /\ primSt' = [primSt EXCEPT ![f] = "ok"] /\ UNCHANGED <<rep, repSt>>
    /\ UNCHANGED <<tg, used, pending, queue, state, late, prim, tried, proc, lock, env, wrong>>

-----------------------------------------------------------------------------
Next ==
    \/ LandDelete \/ SweepOrphan
    \/ \E m \in Msg : ProviderLoses(m)
    \/ \E f \in File :
        \/ SoftDelete(f) \/ DeadlinePasses(f) \/ PurgeSettles(f)
        \/ StartRestore(f) \/ StartPurge(f) \/ StartBackup(f) \/ StartRemove(f)
        \/ OperatorUnlock(f) \/ OperatorReconcile(f)
        \/ \E o \in proc[f] :
            \/ RestoreInspect(f, o) \/ RestoreForward(f, o) \/ RestoreCommit(f, o)
            \/ PurgeCheck(f, o) \/ PurgeReplica(f, o) \/ PurgePrimary(f, o) \/ PurgeCommit(f, o)
            \/ PurgeMarkAndQueue(f, o)
            \/ BackupForward(f, o) \/ RemoveMark(f, o) \/ RemoveDelete(f, o)
            \/ Crash(f, o)

Spec == Init /\ [][Next]_vars

-----------------------------------------------------------------------------
\* INV-DEL-001: no delete TeleStore sent, however late it is carried out, removes
\* a message that a live or recoverable file still needs.
NeededMessageNeverDeleted == ~wrong

\* INV-DEL-002: until the deadline a trashed file has a usable copy to restore
\* from, unless Telegram itself lost the last one.
RestorableUntilDeadline ==
    \A f \in File : (state[f] = "trashed" /\ ~late[f]) => (Usable(f) # {} \/ unlucky[f])

\* The same for live files, and a purge is only ever recorded after the deadline.
LiveFilesKeepACopy == \A f \in File : state[f] = "live" => (Usable(f) # {} \/ unlucky[f])
PurgedOnlyAfterDeadline == \A f \in File : state[f] = "purged" => late[f]

\* A purged file's own messages are gone, or are still on their way out.
PurgeLeavesNothingBehind ==
    \A f \in File : state[f] = "purged" => \A m \in {prim[f]} \cup (IF HasReplica(f) THEN {rep[f]} ELSE {}) :
        m \in tg => \/ [m |-> m, f |-> f] \in queue
                    \/ \E g \in File \ {f} : m = prim[g] \/ m = rep[g]
=============================================================================
