-------------------------------- MODULE Parts --------------------------------
(***************************************************************************)
(* Stage 2 of TeleStore: one large file is received as chunks, grouped     *)
(* into parts, and each part is stored as its own Telegram message.        *)
(*                                                                         *)
(* The model follows the implementation in files/parts/pipeline.py.  The   *)
(* action names are the ones used by the Hypothesis state machine in       *)
(* tests/files/test_parts_state_machine.py, so a disagreement between the  *)
(* design and the code shows up as a failing test with the same story.    *)
(*                                                                         *)
(* What is modelled                                                        *)
(*   - chunks arriving in any order (duplicates are acknowledged without   *)
(*     a state change, so they are stuttering steps), and one optional     *)
(*     corrupt chunk;                                                      *)
(*   - the part window W: chunks are refused for parts at or beyond        *)
(*     Base + W, where Base is the lowest part whose staging bytes still   *)
(*     exist;                                                              *)
(*   - part completion, the in-order whole-file hash cursor, workers that  *)
(*     claim a part under a lease, upload it, and commit;                  *)
(*   - Telegram failures, FloodWait and timeouts with unknown outcome;     *)
(*   - worker crashes at any point, lease expiry at any time (hostile      *)
(*     timing) and recovery that looks the message up by its operation    *)
(*     token;                                                              *)
(*   - finalize, abandonment, user delete / restore / purge, orphan        *)
(*     clean-up, and an optional second file sharing the same messages     *)
(*     (dedup) to exercise reference counting.                             *)
(*                                                                         *)
(* Abstractions (stated honestly)                                          *)
(*   - Bytes are abstracted to the set of chunk ids on disk plus a flag    *)
(*     saying whether a corrupt chunk was written.                         *)
(*   - Recovery's lookup by operation token is perfect.  A missed lookup   *)
(*     in the real system can only create an extra (orphan) message.       *)
(*   - Part sizes are equal; the range arithmetic is checked separately    *)
(*     in PartRanges.tla and by property tests.                            *)
(***************************************************************************)
EXTENDS Naturals, FiniteSets, TLC

CONSTANTS
    N,              \* number of parts
    C,              \* chunks per part
    Workers,        \* worker identities
    W,              \* part window
    MaxCrashes,     \* worker crashes allowed in one behaviour
    MaxFailures,    \* Telegram failures / FloodWaits / timeouts allowed
    MaxMsgs,        \* Telegram messages that may be created
    AllowCorrupt,   \* may one chunk carry the wrong bytes?
    Dedup,          \* model a second file that links the same parts
    HostileLeases   \* may a lease expire while its worker is still alive?

ASSUME N \in Nat \ {0} /\ C \in Nat \ {0} /\ W \in Nat \ {0}

NoWorker == "none"
NoMsg == 0
PartIds == 0..(N - 1)
ChunkIds == 1..C
MsgIds == 1..MaxMsgs
PartStates == {"missing", "staged", "transferring", "stored"}
UploadStates == {"receiving", "finalizing", "completed", "failed", "expired"}
FileStates == {"none", "ready", "trashed", "purged"}
NoContent == [chunks |-> {}, ok |-> TRUE]

VARIABLES
    status,     \* the upload receipt
    recv,       \* recv[p]: chunk ids durably written for part p
    partOk,     \* partOk[p]: FALSE once a corrupt chunk was written to p
    pstate,     \* database state of each part
    snap,       \* content recorded (sha256) when the part became staged
    lease,      \* lease holder of a transferring part (NoWorker = expired)
    deleted,    \* staging bytes of the part were removed
    cursor,     \* parts folded into the whole-file sha256, in order
    hashOk,     \* the folded bytes are the bytes the client meant to send
    pmsg,       \* message recorded for each part (NoMsg if none)
    ws, wp, wm, \* worker phase, part and created message
    msgs,       \* messages that exist in Telegram
    mpart,      \* the part whose operation token message m carries
    mcontent,   \* the bytes message m holds
    nextMsg,    \* next message id Telegram will assign
    orphans,    \* messages queued for guarded deletion (PartOrphan rows)
    deleting,   \* queued messages a deleter has claimed
    cleared,    \* claimed messages whose reference check passed
    file,       \* the StoredFile produced by finalize
    file2,      \* a second file sharing the parts (dedup), if enabled
    crashes, failures, corruptUsed

vars == <<status, recv, partOk, pstate, snap, lease, deleted, cursor, hashOk,
          pmsg, ws, wp, wm, msgs, mpart, mcontent, nextMsg, orphans, file,
          file2, crashes, failures, corruptUsed, deleting, cleared>>

Content(p) == [chunks |-> recv[p], ok |-> partOk[p]]

\* Lowest part whose staging bytes still exist; the window starts here.
Base == IF \E p \in PartIds : ~deleted[p]
        THEN CHOOSE p \in PartIds : ~deleted[p] /\ \A q \in PartIds : ~deleted[q] => p <= q
        ELSE N

FileLive(f) == f \in {"ready", "trashed"}
UploadActive == status \in {"receiving", "finalizing"}

\* INV-PRT-004: the reference check a deleter runs (files/parts/pipeline.py,
\* message_references): a part of an active upload, or of a live or trashed
\* file (or of a dedup-linked file), still uses the message.
Referenced(m) ==
    /\ \E p \in PartIds : pmsg[p] = m
    /\ \/ UploadActive
       \/ FileLive(file)
       \/ (Dedup /\ FileLive(file2))

\* Variable groups, to keep UNCHANGED clauses readable.
rcv == <<recv, partOk, corruptUsed>>
hsh == <<cursor, hashOk>>
wrk == <<ws, wp, wm>>
tg == <<msgs, mpart, mcontent, nextMsg>>
del == <<orphans, deleting, cleared>>
fil == <<file, file2>>
bud == <<crashes, failures>>
prt == <<pstate, snap, lease, deleted, pmsg>>

Init ==
    /\ status = "receiving"
    /\ recv = [p \in PartIds |-> {}]
    /\ partOk = [p \in PartIds |-> TRUE]
    /\ pstate = [p \in PartIds |-> "missing"]
    /\ snap = [p \in PartIds |-> NoContent]
    /\ lease = [p \in PartIds |-> NoWorker]
    /\ deleted = [p \in PartIds |-> FALSE]
    /\ cursor = 0
    /\ hashOk = TRUE
    /\ pmsg = [p \in PartIds |-> NoMsg]
    /\ ws = [w \in Workers |-> "idle"]
    /\ wp = [w \in Workers |-> 0]
    /\ wm = [w \in Workers |-> NoMsg]
    /\ msgs = {}
    /\ mpart = [m \in MsgIds |-> 0]
    /\ mcontent = [m \in MsgIds |-> NoContent]
    /\ nextMsg = 1
    /\ orphans = {}
    /\ deleting = {}
    /\ cleared = {}
    /\ file = "none"
    /\ file2 = "none"
    /\ crashes = 0
    /\ failures = 0
    /\ corruptUsed = FALSE

-----------------------------------------------------------------------------
(* Client and receipt                                                      *)

\* A chunk is written durably at its offset. Only parts inside the window
\* accept bytes, and a staged part never changes again (Stage 1 acknowledges
\* an already-received chunk without rewriting it).
ReceiveChunk(p, c) ==
    /\ status = "receiving"
    /\ p < Base + W
    /\ pstate[p] = "missing"
    /\ ~deleted[p]
    /\ c \notin recv[p]
    /\ recv' = [recv EXCEPT ![p] = @ \cup {c}]
    /\ UNCHANGED <<status, partOk, corruptUsed, prt, hsh, wrk, tg, del, fil, bud>>

ReceiveCorruptChunk(p, c) ==
    /\ AllowCorrupt /\ ~corruptUsed
    /\ status = "receiving"
    /\ p < Base + W
    /\ pstate[p] = "missing"
    /\ ~deleted[p]
    /\ c \notin recv[p]
    /\ recv' = [recv EXCEPT ![p] = @ \cup {c}]
    /\ partOk' = [partOk EXCEPT ![p] = FALSE]
    /\ corruptUsed' = TRUE
    /\ UNCHANGED <<status, prt, hsh, wrk, tg, del, fil, bud>>

\* The client asks to finish once every byte is on the server.
RequestFinalize ==
    /\ status = "receiving"
    /\ \A p \in PartIds : recv[p] = ChunkIds
    /\ status' = "finalizing"
    /\ UNCHANGED <<rcv, prt, hsh, wrk, tg, del, fil, bud>>

\* The client goes away; the receipt expires. A finalizing receipt never
\* expires: it no longer needs the client.
AbandonUpload ==
    /\ status = "receiving"
    /\ status' = "expired"
    /\ UNCHANGED <<rcv, prt, hsh, wrk, tg, del, fil, bud>>

-----------------------------------------------------------------------------
(* Pipeline                                                                *)

\* All chunks of the part are on disk: record its sha256 and stage it.
CompletePart(p) ==
    /\ UploadActive
    /\ pstate[p] = "missing"
    /\ recv[p] = ChunkIds
    /\ pstate' = [pstate EXCEPT ![p] = "staged"]
    /\ snap' = [snap EXCEPT ![p] = Content(p)]
    /\ UNCHANGED <<status, rcv, lease, deleted, pmsg, hsh, wrk, tg, del, fil, bud>>

\* Fold the next part, in order, into the persisted whole-file hash state.
FoldHash ==
    /\ UploadActive
    /\ cursor < N
    /\ pstate[cursor] \in {"staged", "transferring", "stored"}
    /\ ~deleted[cursor]
    /\ cursor' = cursor + 1
    /\ hashOk' = (hashOk /\ partOk[cursor])
    /\ UNCHANGED <<status, rcv, prt, wrk, tg, del, fil, bud>>

ClaimPart(w, p) ==
    /\ UploadActive
    /\ ws[w] = "idle"
    /\ pstate[p] = "staged"
    /\ pstate' = [pstate EXCEPT ![p] = "transferring"]
    /\ lease' = [lease EXCEPT ![p] = w]
    /\ ws' = [ws EXCEPT ![w] = "claimed"]
    /\ wp' = [wp EXCEPT ![w] = p]
    /\ UNCHANGED <<status, rcv, snap, deleted, pmsg, hsh, wm, tg, del, fil, bud>>

\* The worker reads the staged bytes and Telegram stores them as message
\* nextMsg, captioned with the part's operation token.
TelegramUpload(w) ==
    /\ ws[w] = "claimed"
    /\ ~deleted[wp[w]]
    /\ nextMsg <= MaxMsgs
    /\ msgs' = msgs \cup {nextMsg}
    /\ mpart' = [mpart EXCEPT ![nextMsg] = wp[w]]
    /\ mcontent' = [mcontent EXCEPT ![nextMsg] = Content(wp[w])]
    /\ wm' = [wm EXCEPT ![w] = nextMsg]
    /\ ws' = [ws EXCEPT ![w] = "sent"]
    /\ nextMsg' = nextMsg + 1
    /\ UNCHANGED <<status, rcv, prt, hsh, wp, del, fil, bud>>

\* The staging bytes vanished under a worker that had lost its lease.
WorkerAbort(w) ==
    /\ ws[w] = "claimed"
    /\ deleted[wp[w]]
    /\ ws' = [ws EXCEPT ![w] = "idle"]
    /\ UNCHANGED <<status, rcv, prt, hsh, wp, wm, tg, del, fil, bud>>

\* A confirmed failure (or a FloodWait): give the part back if we still
\* hold its lease. Nothing was published.
Release(w) ==
    /\ ws' = [ws EXCEPT ![w] = "idle"]
    /\ failures' = failures + 1
    /\ IF lease[wp[w]] = w /\ pstate[wp[w]] = "transferring"
       THEN /\ pstate' = [pstate EXCEPT ![wp[w]] = "staged"]
            /\ lease' = [lease EXCEPT ![wp[w]] = NoWorker]
       ELSE UNCHANGED <<pstate, lease>>
    /\ UNCHANGED <<status, rcv, snap, deleted, pmsg, hsh, wp, wm, tg, del, fil, crashes>>

TelegramFail(w) ==
    /\ ws[w] = "claimed"
    /\ failures < MaxFailures
    /\ Release(w)

TelegramFloodWait(w) ==
    /\ ws[w] = "claimed"
    /\ failures < MaxFailures
    /\ Release(w)

\* The request timed out: Telegram may or may not have published the
\* message. The part stays transferring until its lease expires.
TelegramTimeout(w) ==
    /\ ws[w] = "claimed"
    /\ ~deleted[wp[w]]
    /\ failures < MaxFailures
    /\ failures' = failures + 1
    /\ ws' = [ws EXCEPT ![w] = "idle"]
    /\ \/ /\ nextMsg <= MaxMsgs
          /\ msgs' = msgs \cup {nextMsg}
          /\ mpart' = [mpart EXCEPT ![nextMsg] = wp[w]]
          /\ mcontent' = [mcontent EXCEPT ![nextMsg] = Content(wp[w])]
          /\ nextMsg' = nextMsg + 1
       \/ UNCHANGED tg
    /\ UNCHANGED <<status, rcv, prt, hsh, wp, wm, del, fil, crashes>>

\* Commit is one compare-and-swap on (state, lease token). A worker whose
\* lease was lost reads the part afterwards and, unless the part already
\* points at its message, queues the message for deletion in a second step.
CommitPart(w) ==
    /\ ws[w] = "sent"
    /\ LET p == wp[w] IN
       IF lease[p] = w /\ pstate[p] = "transferring"
       THEN /\ pstate' = [pstate EXCEPT ![p] = "stored"]
            /\ pmsg' = [pmsg EXCEPT ![p] = wm[w]]
            /\ lease' = [lease EXCEPT ![p] = NoWorker]
            /\ ws' = [ws EXCEPT ![w] = "idle"]
       ELSE /\ ws' = [ws EXCEPT ![w] = IF pmsg[p] = wm[w] THEN "idle" ELSE "queueing"]
            /\ UNCHANGED <<pstate, pmsg, lease>>
    /\ UNCHANGED <<status, rcv, snap, deleted, hsh, wp, wm, tg, del, fil, bud>>

QueueLostMessage(w) ==
    /\ ws[w] = "queueing"
    /\ orphans' = orphans \cup {wm[w]}
    /\ ws' = [ws EXCEPT ![w] = "idle"]
    /\ UNCHANGED <<status, rcv, prt, hsh, wp, wm, tg, deleting, cleared, fil, bud>>

\* A worker process dies at any point (before or after its commit).
Crash(w) ==
    /\ crashes < MaxCrashes
    /\ ws[w] # "idle"
    /\ ws' = [ws EXCEPT ![w] = "idle"]
    /\ crashes' = crashes + 1
    /\ UNCHANGED <<status, rcv, prt, hsh, wp, wm, tg, del, fil, failures>>

\* Leases expire on time. With hostile timing they may expire while the
\* worker is still running; otherwise only for a dead (idle) worker.
ExpireLease(p) ==
    /\ pstate[p] = "transferring"
    /\ lease[p] # NoWorker
    /\ HostileLeases \/ ws[lease[p]] = "idle" \/ wp[lease[p]] # p
    /\ lease' = [lease EXCEPT ![p] = NoWorker]
    /\ UNCHANGED <<status, rcv, pstate, snap, deleted, pmsg, hsh, wrk, tg, del, fil, bud>>

\* Recovery of an expired transfer: a message carrying the part's token and
\* the staged bytes, and not queued for deletion, is confirmation; anything
\* else sends the part back to staged.
Adoptable(p) == {m \in msgs : mpart[m] = p /\ mcontent[m] = snap[p] /\ m \notin orphans}

RecoverPart(p) ==
    /\ pstate[p] = "transferring"
    /\ lease[p] = NoWorker
    /\ IF Adoptable(p) # {}
       THEN \E m \in Adoptable(p) :
              /\ pstate' = [pstate EXCEPT ![p] = "stored"]
              /\ pmsg' = [pmsg EXCEPT ![p] = m]
       ELSE /\ pstate' = [pstate EXCEPT ![p] = "staged"]
            /\ UNCHANGED pmsg
    /\ UNCHANGED <<status, rcv, snap, lease, deleted, hsh, wrk, tg, del, fil, bud>>

\* Staging bytes go only after the part is stored AND folded into the hash.
DropStaging(p) ==
    /\ UploadActive
    /\ pstate[p] = "stored"
    /\ p < cursor
    /\ ~deleted[p]
    /\ deleted' = [deleted EXCEPT ![p] = TRUE]
    /\ UNCHANGED <<status, rcv, pstate, snap, lease, pmsg, hsh, wrk, tg, del, fil, bud>>

\* All parts stored and hashed: compare the whole-file sha256, then the
\* file becomes ready in the same transaction.
Finalize ==
    /\ status = "finalizing"
    /\ \A p \in PartIds : pstate[p] = "stored"
    /\ cursor = N
    /\ IF hashOk
       THEN /\ status' = "completed"
            /\ file' = "ready"
       ELSE /\ status' = "failed"
            /\ UNCHANGED file
    /\ UNCHANGED <<rcv, prt, hsh, wrk, tg, del, file2, bud>>

\* A failed or abandoned upload releases its staging bytes and queues the
\* messages of its stored parts for guarded deletion.
CleanupAbandoned(p) ==
    /\ status \in {"failed", "expired"}
    /\ \/ ~deleted[p]
       \/ pmsg[p] # NoMsg /\ pmsg[p] \notin orphans /\ pmsg[p] \in msgs
    /\ deleted' = [deleted EXCEPT ![p] = TRUE]
    /\ orphans' = IF pmsg[p] # NoMsg /\ pmsg[p] \in msgs
                  THEN orphans \cup {pmsg[p]} ELSE orphans
    /\ UNCHANGED <<status, rcv, pstate, snap, lease, pmsg, hsh, wrk, tg, deleting, cleared, fil, bud>>

\* Deletion is three steps, as in the code: claim the queued row, re-check
\* the references, then ask Telegram to delete.
ClaimOrphan(m) ==
    /\ m \in orphans \ deleting
    /\ m \in msgs
    /\ deleting' = deleting \cup {m}
    /\ UNCHANGED <<status, rcv, prt, hsh, wrk, tg, orphans, cleared, fil, bud>>

CheckOrphan(m) ==
    /\ m \in deleting \ cleared
    /\ IF Referenced(m)
       THEN /\ orphans' = orphans \ {m}      \* resolved as "referenced"
            /\ deleting' = deleting \ {m}
            /\ UNCHANGED cleared
       ELSE /\ cleared' = cleared \cup {m}
            /\ UNCHANGED <<orphans, deleting>>
    /\ UNCHANGED <<status, rcv, prt, hsh, wrk, tg, fil, bud>>

DeleteOrphan(m) ==
    /\ m \in cleared
    /\ msgs' = msgs \ {m}
    /\ orphans' = orphans \ {m}
    /\ deleting' = deleting \ {m}
    /\ cleared' = cleared \ {m}
    /\ UNCHANGED <<status, rcv, prt, hsh, wrk, mpart, mcontent, nextMsg, fil, bud>>

-----------------------------------------------------------------------------
(* The user                                                                *)

TrashFile ==
    /\ file = "ready"
    /\ file' = "trashed"
    /\ UNCHANGED <<status, rcv, prt, hsh, wrk, tg, del, file2, bud>>

RestoreFile ==
    /\ file = "trashed"
    /\ file' = "ready"
    /\ UNCHANGED <<status, rcv, prt, hsh, wrk, tg, del, file2, bud>>

\* Purge queues every part message; deletion applies the reference check.
PurgeFile ==
    /\ file = "trashed"
    /\ file' = "purged"
    /\ orphans' = orphans \cup ({pmsg[p] : p \in PartIds} \cap msgs)
    /\ UNCHANGED <<status, rcv, prt, hsh, wrk, tg, deleting, cleared, file2, bud>>

\* Dedup: a second file links the already stored parts.
DedupLink ==
    /\ Dedup
    /\ file = "ready"
    /\ file2 = "none"
    /\ file2' = "ready"
    /\ UNCHANGED <<status, rcv, prt, hsh, wrk, tg, del, file, bud>>

TrashLinkedFile ==
    /\ file2 = "ready"
    /\ file2' = "trashed"
    /\ UNCHANGED <<status, rcv, prt, hsh, wrk, tg, del, file, bud>>

PurgeLinkedFile ==
    /\ file2 = "trashed"
    /\ file2' = "purged"
    /\ orphans' = orphans \cup ({pmsg[p] : p \in PartIds} \cap msgs)
    /\ UNCHANGED <<status, rcv, prt, hsh, wrk, tg, deleting, cleared, file, bud>>

-----------------------------------------------------------------------------
SystemNext ==
    \/ \E p \in PartIds : CompletePart(p) \/ DropStaging(p) \/ RecoverPart(p)
                          \/ CleanupAbandoned(p)
    \/ FoldHash
    \/ \E w \in Workers : \E p \in PartIds : ClaimPart(w, p)
    \/ \E w \in Workers : TelegramUpload(w) \/ CommitPart(w) \/ WorkerAbort(w)
    \/ Finalize
    \/ \E w \in Workers : QueueLostMessage(w)
    \/ \E m \in MsgIds : ClaimOrphan(m) \/ CheckOrphan(m) \/ DeleteOrphan(m)

EnvNext ==
    \/ \E p \in PartIds, c \in ChunkIds : ReceiveChunk(p, c) \/ ReceiveCorruptChunk(p, c)
    \/ RequestFinalize \/ AbandonUpload
    \/ \E w \in Workers : TelegramFail(w) \/ TelegramFloodWait(w)
                          \/ TelegramTimeout(w) \/ Crash(w)
    \/ \E p \in PartIds : ExpireLease(p)
    \/ TrashFile \/ RestoreFile \/ PurgeFile
    \/ DedupLink \/ TrashLinkedFile \/ PurgeLinkedFile

Next == SystemNext \/ EnvNext

\* Fairness for the liveness check (INV-PRT-009): the server keeps working,
\* the client keeps sending until it finishes (it may also give up), expired
\* leases are noticed, and Telegram failures are finite (MaxFailures).
Fairness ==
    /\ \A p \in PartIds : WF_vars(CompletePart(p)) /\ WF_vars(DropStaging(p))
                          /\ WF_vars(RecoverPart(p)) /\ WF_vars(ExpireLease(p))
    /\ WF_vars(FoldHash)
    /\ \A w \in Workers : WF_vars(TelegramUpload(w)) /\ WF_vars(CommitPart(w))
                          /\ WF_vars(WorkerAbort(w))
    /\ WF_vars(\E w \in Workers, p \in PartIds : ClaimPart(w, p))
    /\ WF_vars(Finalize)
    /\ WF_vars(\E p \in PartIds, c \in ChunkIds : ReceiveChunk(p, c))
    /\ WF_vars(RequestFinalize)

Spec == Init /\ [][Next]_vars

\* Workers are interchangeable; safety runs use this symmetry.
WorkerSymmetry == Permutations(Workers)
LiveSpec == Spec /\ Fairness

-----------------------------------------------------------------------------
(* Properties                                                              *)

TypeOK ==
    /\ status \in UploadStates
    /\ pstate \in [PartIds -> PartStates]
    /\ lease \in [PartIds -> Workers \cup {NoWorker}]
    /\ cursor \in 0..N
    /\ msgs \subseteq MsgIds
    /\ orphans \subseteq MsgIds
    /\ cleared \subseteq deleting /\ deleting \subseteq orphans
    /\ file \in FileStates /\ file2 \in FileStates

\* INV-PRT-001: ready (or trashed, i.e. restorable) only when every part is
\* stored, every byte was hashed in order and the whole-file hash matched.
ReadyImpliesComplete ==
    FileLive(file) =>
        /\ \A p \in PartIds : pstate[p] = "stored" /\ pmsg[p] # NoMsg
        /\ cursor = N
        /\ hashOk
        /\ \A p \in PartIds : partOk[p]

\* INV-PRT-002: parts p*C .. p*C+C-1 tile 0 .. N*C-1 with no gap or overlap.
Offset(p) == p * C
PartsCoverFile ==
    /\ Offset(0) = 0
    /\ \A p \in PartIds : p < N - 1 => Offset(p) + C = Offset(p + 1)
    /\ Offset(N - 1) + C = N * C

\* INV-PRT-003: a stored part's message holds exactly the bytes hashed when
\* the part was staged.
StoredPartMatchesHash ==
    \A p \in PartIds : pstate[p] = "stored" => mcontent[pmsg[p]] = snap[p]

\* INV-PRT-004: no message that a live upload, live/trashed file or dedup
\* link still uses is ever deleted.
NoReferencedMessageDeleted ==
    \A p \in PartIds :
        (pstate[p] = "stored" /\ (UploadActive \/ FileLive(file) \/ (Dedup /\ FileLive(file2))))
            => pmsg[p] \in msgs

\* INV-PRT-006: at most W parts have bytes in staging.
WindowBound ==
    Cardinality({p \in PartIds : recv[p] # {} /\ ~deleted[p]}) <= W

\* INV-PRT-007: every part is in exactly one of the four states (TypeOK),
\* "stored" always rests on a confirmed message for that part, a lease only
\* exists on a transferring part, and staging bytes are dropped only after
\* the part is stored and hashed (or the upload ended).
CrashSafeStates ==
    /\ \A p \in PartIds : pstate[p] = "stored" => pmsg[p] # NoMsg /\ mpart[pmsg[p]] = p
    /\ \A p \in PartIds : lease[p] # NoWorker => pstate[p] = "transferring"
    /\ \A p \in PartIds : (deleted[p] /\ UploadActive) => pstate[p] = "stored" /\ p < cursor

Safety ==
    /\ TypeOK /\ ReadyImpliesComplete /\ PartsCoverFile /\ StoredPartMatchesHash
    /\ NoReferencedMessageDeleted /\ WindowBound /\ CrashSafeStates

\* INV-PRT-009: once every byte is received and finalize is requested, the
\* upload ends as ready or as a clear failure; and a receiving upload never
\* deadlocks on its window.
FinalizeEventuallyEnds == (status = "finalizing") ~> (status \in {"completed", "failed"})
ReceivingEventuallyEnds == (status = "receiving") ~> (status # "receiving")
UploadsComplete == FinalizeEventuallyEnds /\ ReceivingEventuallyEnds
=============================================================================
