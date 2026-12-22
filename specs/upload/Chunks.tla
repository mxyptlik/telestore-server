------------------------------- MODULE Chunks -------------------------------
(***************************************************************************)
(* Stage 1: parallel, out-of-order resumable chunk receipt and finalize.   *)
(*                                                                         *)
(* Models files/parallel_chunks.py and the resumable endpoints in          *)
(* files/views.py. Every HTTP chunk request is a little process:           *)
(*                                                                         *)
(*   SendChunk -> ReserveRead -> ReserveSwap -> Write -> CommitRead        *)
(*             -> CommitSwap                     (or Write -> WriteFails   *)
(*                                                 -> Release)             *)
(*                                                                         *)
(* ReserveRead/CommitRead read the receipt row, the *Swap steps are the    *)
(* compare-and-swap on range_version: every change to the row bumps the    *)
(* version, so a swap succeeds only if nothing changed since the read      *)
(* (modelled by the flag unchanged[r]; no unbounded counter). Finalize is StartFinalize -> FinCheck (the   *)
(* select_for_update transaction that sets FINALIZING) -> Stage (copy the  *)
(* receipt bytes into staging, hash, create the job under its unique       *)
(* idempotency key) -> Link (point the receipt at the job). Crash drops    *)
(* every in-progress request and finalize call; the database and fsynced  *)
(* bytes survive. ExpireLease is time passing a reservation's lease.       *)
(*                                                                         *)
(* Bytes are modelled as Size units; "good" is the file's true content,    *)
(* "bad" is anything else a (possibly misbehaving) client may send.        *)
(* tests/files/test_eval_chunk_machine.py drives the real code with the    *)
(* same action names.                                                      *)
(***************************************************************************)
EXTENDS Naturals, FiniteSets, TLC

CONSTANTS
    Size,               \* bytes in the file (units)
    Req,                \* concurrent chunk request slots
    Fin,                \* concurrent finalize request slots
    MaxParallel,        \* UPLOAD_RESUMABLE_MAX_PARALLEL_CHUNKS
    MaxCrashes,         \* server crashes allowed in one behaviour
    LeaseOutlivesWrite, \* assumption: a lease never expires while its writer is writing
    LeaseCoversCommit,  \* assumption: ... nor between its write and its commit (liveness only)
    HonestClient,       \* TRUE: clients only ever send the file's true bytes
    Digest,             \* TRUE: a SHA-256 of the true file is known at finalize
    ResetChecksVersion  \* TRUE: the fixed code (F-2); FALSE: Stage 1 as first written

ASSUME Size \in Nat \ {0} /\ MaxParallel \in Nat \ {0} /\ MaxCrashes \in Nat
ASSUME LeaseOutlivesWrite \in BOOLEAN /\ HonestClient \in BOOLEAN /\ Digest \in BOOLEAN
ASSUME ResetChecksVersion \in BOOLEAN /\ LeaseCoversCommit \in BOOLEAN

Pos       == 0..(Size - 1)
Intervals == {iv \in (0..(Size - 1)) \X (1..Size) : iv[1] < iv[2]}
Units(iv) == iv[1]..(iv[2] - 1)
Data      == IF HonestClient THEN {"good"} ELSE {"good", "bad"}
Tok       == 1..(Cardinality(Req) + MaxParallel + 1)
NoIv      == <<0, 0>>
Idle      == [pc |-> "idle", iv |-> NoIv, d |-> "none", tok |-> 0, live |-> {}]

VARIABLES
    disk,       \* receipt file content per unit: "none" | "good" | "bad"
    rec,        \* units recorded in received_ranges
    recData,    \* the data the request that recorded each unit sent
    inflight,   \* reservations in inflight_ranges: [tok, iv]
    expired,    \* tokens whose lease has passed (time, not a row change)
    status,     \* "receiving" | "finalizing" | "completed"
    req,        \* chunk request processes
    unchanged,  \* unchanged[p]: range_version is still the one request/finalize p read
    fin,        \* finalize request processes: "idle" | "check" | "stage" | "link"
    jobExists,  \* an UploadJob exists under this receipt's idempotency key
    jobs,       \* how many UploadJobs were ever created for this receipt
    jobData,    \* the staged bytes of that job
    linked,     \* receipt.upload_job is set
    crashes,
    rewrote,    \* history: some Write hit an already-recorded unit
    doubleRec   \* history: some commit recorded an already-recorded unit

vars == <<disk, rec, recData, inflight, expired, status, req, unchanged, fin,
          jobExists, jobs, jobData, linked, crashes, rewrote, doubleRec>>

Toks(S)    == {e.tok : e \in S}
Live       == {e \in inflight : e.tok \notin expired}
UsedToks   == Toks(inflight) \cup {req[r].tok : r \in Req}
FreshTok   == CHOOSE t \in Tok : t \notin UsedToks
ActiveUnits == UNION {Units(req[r].iv) : r \in {x \in Req : req[x].pc # "idle"}}
Empty      == [u \in Pos |-> "none"]

TypeOK ==
    /\ disk \in [Pos -> {"none", "good", "bad"}]
    /\ recData \in [Pos -> {"none", "good", "bad"}]
    /\ rec \subseteq Pos
    /\ \A e \in inflight : e.tok \in Tok /\ e.iv \in Intervals
    /\ expired \subseteq Toks(inflight)
    /\ status \in {"receiving", "finalizing", "completed"}
    /\ \A r \in Req : req[r].pc \in {"idle", "reserve", "reserve_swap", "write", "commit", "commit_swap", "release"}
    /\ unchanged \in [Req \cup Fin -> BOOLEAN]
    /\ fin \in [Fin -> {"idle", "check", "stage", "link"}]
    /\ jobExists \in BOOLEAN /\ linked \in BOOLEAN /\ jobs \in Nat
    /\ crashes \in 0..MaxCrashes

Init ==
    /\ disk = Empty /\ rec = {} /\ recData = Empty
    /\ inflight = {} /\ expired = {} /\ status = "receiving"
    /\ req = [r \in Req |-> Idle] /\ unchanged = [p \in Req \cup Fin |-> FALSE]
    /\ fin = [f \in Fin |-> "idle"]
    /\ jobExists = FALSE /\ jobs = 0 /\ jobData = Empty /\ linked = FALSE
    /\ crashes = 0 /\ rewrote = FALSE /\ doubleRec = FALSE

-----------------------------------------------------------------------------
(* Chunk requests *)

\* Every change to the receipt row bumps range_version: reads taken before it
\* can no longer swap.
Bump == unchanged' = [p \in Req \cup Fin |-> FALSE]


SendChunk(r, iv, d) ==
    /\ req[r].pc = "idle"
    /\ ~linked
    /\ req' = [req EXCEPT ![r] = [Idle EXCEPT !.pc = "reserve", !.iv = iv, !.d = d]]
    /\ UNCHANGED <<unchanged, disk, rec, recData, inflight, expired, status, fin, jobExists, jobs, jobData, linked, crashes, rewrote, doubleRec>>

\* A well-behaved client only sends bytes it does not know to be received or in flight.
SendMissing(r) ==
    \E iv \in Intervals : Units(iv) \cap (rec \cup ActiveUnits) = {} /\ SendChunk(r, iv, "good")

\* reserve(): read the row and decide. Refusals end the request (closed,
\* duplicate - acknowledged without writing -, conflict, in_flight, busy).
ReserveRead(r) ==
    /\ req[r].pc = "reserve"
    /\ LET U == Units(req[r].iv) IN
         IF \/ status # "receiving"
            \/ U \cap rec # {}
            \/ \E e \in Live : Units(e.iv) \cap U # {}
            \/ Cardinality(Live) >= MaxParallel
         THEN /\ req' = [req EXCEPT ![r] = Idle]
              /\ UNCHANGED unchanged
         ELSE /\ req' = [req EXCEPT ![r].pc = "reserve_swap", ![r].tok = FreshTok, ![r].live = Live]
              /\ unchanged' = [unchanged EXCEPT ![r] = TRUE]
    /\ UNCHANGED <<disk, rec, recData, inflight, expired, status, fin, jobExists, jobs, jobData, linked, crashes, rewrote, doubleRec>>

\* _swap(): write [*live_reservations, new] only if range_version is unchanged.
ReserveSwap(r) ==
    /\ req[r].pc = "reserve_swap"
    /\ IF unchanged[r]
       THEN /\ inflight' = req[r].live \cup {[tok |-> req[r].tok, iv |-> req[r].iv]}
            /\ expired' = expired \cap Toks(inflight')
            /\ req' = [req EXCEPT ![r].pc = "write", ![r].live = {}]
            /\ Bump
       ELSE /\ req' = [req EXCEPT ![r].pc = "reserve", ![r].tok = 0, ![r].live = {}]
            /\ UNCHANGED <<inflight, expired, unchanged>>
    /\ UNCHANGED <<disk, rec, recData, status, fin, jobExists, jobs, jobData, linked, crashes, rewrote, doubleRec>>

\* write_at(): bytes are written and fsynced with no lock held.
Write(r) ==
    /\ req[r].pc = "write"
    /\ disk' = [u \in Pos |-> IF u \in Units(req[r].iv) THEN req[r].d ELSE disk[u]]
    /\ rewrote' = (rewrote \/ Units(req[r].iv) \cap rec # {})
    /\ req' = [req EXCEPT ![r].pc = "commit"]
    /\ UNCHANGED <<unchanged, rec, recData, inflight, expired, status, fin, jobExists, jobs, jobData, linked, crashes, doubleRec>>

\* Disk full / receipt bytes removed: the view releases the reservation.
WriteFails(r) ==
    /\ req[r].pc = "write"
    /\ req' = [req EXCEPT ![r].pc = "release"]
    /\ UNCHANGED <<unchanged, disk, rec, recData, inflight, expired, status, fin, jobExists, jobs, jobData, linked, crashes, rewrote, doubleRec>>

\* release(): its own read/swap loop, modelled as one step (it only removes
\* its own token and gives up once the receipt is no longer receiving).
Release(r) ==
    /\ req[r].pc = "release"
    /\ IF status = "receiving" /\ req[r].tok \in Toks(inflight)
       THEN /\ inflight' = {e \in inflight : e.tok # req[r].tok}
            /\ expired' = expired \cap Toks(inflight')
            /\ Bump
       ELSE UNCHANGED <<inflight, expired, unchanged>>
    /\ req' = [req EXCEPT ![r] = Idle]
    /\ UNCHANGED <<disk, rec, recData, status, fin, jobExists, jobs, jobData, linked, crashes, rewrote, doubleRec>>

\* commit(): the token must still be in the raw inflight list (an expired but
\* not yet dropped reservation still commits) and the receipt still receiving.
CommitRead(r) ==
    /\ req[r].pc = "commit"
    /\ IF req[r].tok \notin Toks(inflight) \/ status # "receiving"
       THEN /\ req' = [req EXCEPT ![r] = Idle]
            /\ UNCHANGED unchanged
       ELSE /\ req' = [req EXCEPT ![r].pc = "commit_swap"]
            /\ unchanged' = [unchanged EXCEPT ![r] = TRUE]
    /\ UNCHANGED <<disk, rec, recData, inflight, expired, status, fin, jobExists, jobs, jobData, linked, crashes, rewrote, doubleRec>>

CommitSwap(r) ==
    /\ req[r].pc = "commit_swap"
    /\ IF unchanged[r]
       THEN LET U == Units(req[r].iv) IN
            /\ doubleRec' = (doubleRec \/ U \cap rec # {})
            /\ rec' = rec \cup U
            /\ recData' = [u \in Pos |-> IF u \in U THEN req[r].d ELSE recData[u]]
            /\ inflight' = {e \in inflight : e.tok # req[r].tok}
            /\ expired' = expired \cap Toks(inflight')
            /\ req' = [req EXCEPT ![r] = Idle]
            /\ Bump
       ELSE /\ req' = [req EXCEPT ![r].pc = "commit"]
            /\ UNCHANGED <<rec, recData, inflight, expired, doubleRec, unchanged>>
    /\ UNCHANGED <<disk, status, fin, jobExists, jobs, jobData, linked, crashes, rewrote>>

\* Time passes a reservation's lease (UPLOAD_RESUMABLE_CHUNK_LEASE_SECONDS).
\* Expiry is not a row change: it does not bump range_version.
ExpireLease(t) ==
    /\ t \in Toks(inflight) \ expired
    /\ LeaseOutlivesWrite => ~\E r \in Req : req[r].tok = t /\ req[r].pc = "write"
    /\ LeaseCoversCommit => ~\E r \in Req : req[r].tok = t /\ req[r].pc \in {"commit", "commit_swap"}
    /\ expired' = expired \cup {t}
    /\ UNCHANGED <<unchanged, disk, rec, recData, inflight, status, req, fin, jobExists, jobs, jobData, linked, crashes, rewrote, doubleRec>>

-----------------------------------------------------------------------------
(* Finalize *)

StartFinalize(f) ==
    /\ fin[f] = "idle"
    /\ ~linked
    /\ fin' = [fin EXCEPT ![f] = "check"]
    /\ UNCHANGED <<unchanged, disk, rec, recData, inflight, expired, status, req, jobExists, jobs, jobData, linked, crashes, rewrote, doubleRec>>

\* One select_for_update transaction. _recover_accepted_resumable_job links an
\* existing job first; otherwise only a complete receipt becomes FINALIZING
\* (which also clears every reservation and bumps range_version).
FinCheck(f) ==
    /\ fin[f] = "check"
    /\ IF jobExists
       THEN /\ linked' = TRUE /\ status' = "completed"
            /\ fin' = [fin EXCEPT ![f] = "idle"]
            /\ Bump
            /\ UNCHANGED <<inflight, expired>>
       ELSE IF rec # Pos
       THEN /\ fin' = [fin EXCEPT ![f] = "idle"]
            /\ UNCHANGED <<inflight, expired, status, linked, unchanged>>
       ELSE /\ status' = "finalizing" /\ inflight' = {} /\ expired' = {}
            /\ fin' = [fin EXCEPT ![f] = "stage"]
            /\ unchanged' = [p \in Req \cup Fin |-> p = f]   \* bumps, and f remembers the new version
            /\ UNCHANGED linked
    /\ UNCHANGED <<disk, rec, recData, req, jobExists, jobs, jobData, crashes, rewrote, doubleRec>>

\* create_upload_job(): copy and hash the receipt bytes outside any lock. A
\* digest mismatch resets the receipt (unless a job already won, or - since
\* the F-2 fix - the receipt changed after this finalize marked it);
\* otherwise the job is created once under the unique idempotency key (a
\* concurrent finalize replays the existing job).
Stage(f) ==
    /\ fin[f] = "stage"
    /\ IF Digest /\ \E u \in Pos : disk[u] # "good"
       THEN /\ IF jobExists
               THEN /\ linked' = TRUE /\ status' = "completed"
                    /\ Bump
                    /\ UNCHANGED <<disk, rec, recData, inflight, expired>>
               ELSE IF ResetChecksVersion /\ ~unchanged[f]
               THEN UNCHANGED <<disk, rec, recData, inflight, expired, status, linked, unchanged>>
               ELSE /\ disk' = Empty /\ rec' = {} /\ recData' = Empty
                    /\ inflight' = {} /\ expired' = {} /\ status' = "receiving"
                    /\ Bump
                    /\ UNCHANGED linked
            /\ fin' = [fin EXCEPT ![f] = "idle"]
            /\ UNCHANGED <<jobExists, jobs, jobData>>
       ELSE /\ IF jobExists
               THEN UNCHANGED <<jobExists, jobs, jobData>>
               ELSE /\ jobExists' = TRUE /\ jobs' = jobs + 1 /\ jobData' = disk
            /\ fin' = [fin EXCEPT ![f] = "link"]
            /\ UNCHANGED <<disk, rec, recData, inflight, expired, status, linked, unchanged>>
    /\ UNCHANGED <<req, crashes, rewrote, doubleRec>>

Link(f) ==
    /\ fin[f] = "link"
    /\ linked' = TRUE /\ status' = "completed"
    /\ fin' = [fin EXCEPT ![f] = "idle"]
    /\ Bump
    /\ UNCHANGED <<disk, rec, recData, inflight, expired, req, jobExists, jobs, jobData, crashes, rewrote, doubleRec>>

\* The server process dies: requests in progress vanish, durable state stays.
Crash ==
    /\ crashes < MaxCrashes
    /\ crashes' = crashes + 1
    /\ req' = [r \in Req |-> Idle]
    /\ unchanged' = [p \in Req \cup Fin |-> FALSE]
    /\ fin' = [f \in Fin |-> "idle"]
    /\ UNCHANGED <<disk, rec, recData, inflight, expired, status, jobExists, jobs, jobData, linked, rewrote, doubleRec>>

RequestStep(r) ==
    \/ ReserveRead(r) \/ ReserveSwap(r) \/ Write(r) \/ CommitRead(r) \/ CommitSwap(r) \/ Release(r)

FinalizeStep(f) == FinCheck(f) \/ Stage(f) \/ Link(f)

Next ==
    \/ \E r \in Req, iv \in Intervals, d \in Data : SendChunk(r, iv, d)
    \/ \E r \in Req : RequestStep(r) \/ WriteFails(r)
    \/ \E t \in Tok : ExpireLease(t)
    \/ \E f \in Fin : StartFinalize(f) \/ FinalizeStep(f)
    \/ Crash

Spec == Init /\ [][Next]_vars

\* Liveness: the client keeps resending what is missing and keeps calling
\* finalize; the server keeps running its requests; leases keep expiring; and
\* the disk eventually has room (a write that keeps being attempted eventually
\* succeeds: strong fairness, because WriteFails may also happen). Crashes are
\* finite and never forced. TLC showed both assumptions are needed (specs/README.md,
\* L-1: a write may fail forever; L-2: leases expiring between write and commit
\* can starve two requests forever), so the liveness model sets LeaseCoversCommit.
Fairness ==
    /\ \A r \in Req : WF_vars(SendMissing(r)) /\ WF_vars(RequestStep(r)) /\ SF_vars(Write(r))
    /\ \A t \in Tok : WF_vars(ExpireLease(t))
    /\ \A f \in Fin : WF_vars(StartFinalize(f)) /\ WF_vars(FinalizeStep(f))

\* The liveness promise is to a well-behaved client: it only sends missing
\* bytes. (TLC shows a misbehaving client can keep its own upload from ever
\* completing by resending overlapping chunks; that harms only itself.)
HonestNext ==
    \/ \E r \in Req : SendMissing(r)
    \/ \E r \in Req : RequestStep(r) \/ WriteFails(r)
    \/ \E t \in Tok : ExpireLease(t)
    \/ \E f \in Fin : StartFinalize(f) \/ FinalizeStep(f)
    \/ Crash

LiveSpec == Init /\ [][HonestNext]_vars /\ Fairness

\* Request and finalize slots are interchangeable (safety checks only).
Symmetry == Permutations(Req) \cup Permutations(Fin)

-----------------------------------------------------------------------------
(* Properties (ledger IDs in brackets) *)

\* [INV-CHK-001] A recorded byte holds what the request that recorded it sent.
RecordedBytesAreClientBytes == \A u \in rec : disk[u] = recData[u]

\* [INV-CHK-001] A request never writes bytes that are already recorded
\* (a duplicate is acknowledged without rewriting).
DuplicateNeverRewrites == \A r \in Req : req[r].pc = "write" => Units(req[r].iv) \cap rec = {}

\* [INV-CHK-003] No two requests may write overlapping bytes at the same time.
NoConcurrentOverlap ==
    \A r1, r2 \in Req : (r1 # r2 /\ req[r1].pc = "write" /\ req[r2].pc = "write")
                         => Units(req[r1].iv) \cap Units(req[r2].iv) = {}

\* [INV-CHK-003] History: no write ever landed on recorded bytes.
RecordedNeverRewritten == ~rewrote

\* [INV-CHK-004] Every byte is recorded by exactly one committed chunk.
RecordedDisjoint == ~doubleRec

\* [INV-CHK-002, INV-UPL-004] A job is only made from a complete receipt.
FinalizeImpliesComplete ==
    /\ jobExists => \A u \in Pos : jobData[u] # "none"
    /\ linked => jobExists

\* [INV-CHK-002, INV-UPL-001] With a known digest, only the true bytes are accepted.
FinalizeImpliesHashMatch == (Digest /\ jobExists) => \A u \in Pos : jobData[u] = "good"

\* [INV-CHK-006] Reservations never exceed the server's parallel limit.
InflightBounded == Cardinality(inflight) <= MaxParallel

\* [INV-CHK-007, INV-UPL-002] Any number of finalize calls create at most one job.
AtMostOneJob == jobs <= 1

\* [INV-CHK-007] A completed receipt points at its one job.
LinkedJobIsTheReceiptJob ==
    /\ (status = "completed") <=> linked
    /\ linked => jobExists

\* [INV-CHK-008, INV-UPL-004] With a persistent client, the upload completes.
EventuallyFinalized == <>linked

=============================================================================
