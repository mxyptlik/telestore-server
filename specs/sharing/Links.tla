------------------------------- MODULE Links -------------------------------
(***************************************************************************)
(* Public share links of one file (INV-SHR-001).                           *)
(*                                                                         *)
(* Models files/views.py (update_file_sharing, make_share_token,           *)
(* has_signed_share_access, can_access_file) and the parts of              *)
(* core/recovery.py that touch sharing (soft_delete, restore).             *)
(*                                                                         *)
(* A share with an expiry hands out a signed token holding the row's       *)
(* share_version and expiry; the file view accepts it only while both      *)
(* still match the row. A share without an expiry has no token: the plain  *)
(* file URL works for anyone while the file is public.                     *)
(*                                                                         *)
(* BumpOnChange = TRUE is the intended design: any change to a public      *)
(* share (un-share, or a different expiry) raises share_version. FALSE is  *)
(* the code before the S-1 fix, where only trash and restore raise it.     *)
(*                                                                         *)
(* AtomicShare = TRUE: one share request compares and writes the row in    *)
(* one database step, and only while the file is not trashed. FALSE: it    *)
(* reads the row, then writes "the version I read, plus one" later.        *)
(*                                                                         *)
(* Trash and restore read the row, may take a while (Telegram checks), and *)
(* write later. The recovery operation lock keeps them apart from each     *)
(* other, but not from share requests. AtomicRecovery = TRUE: their write  *)
(* raises the version the row has now; FALSE (finding S-2): it writes the  *)
(* version read earlier plus one, which can move share_version backwards.  *)
(***************************************************************************)
EXTENDS Naturals

CONSTANTS
    Req,            \* share requests that may be in flight (AtomicShare = FALSE only)
    MaxTime,        \* clock and expiry values are 1..MaxTime
    MaxVer,         \* bound on share_version, to keep the model finite
    BumpOnChange,
    AtomicShare,
    AtomicRecovery

ASSUME MaxTime \in Nat \ {0} /\ MaxVer \in Nat /\ BumpOnChange \in BOOLEAN /\ AtomicShare \in BOOLEAN
ASSUME AtomicRecovery \in BOOLEAN

Never == 0                       \* public_expires_at is NULL
Expiry == 0..MaxTime
Token == [ver : 0..MaxVer, exp : 1..MaxTime]
\* What a share request asks for: private, or public with an expiry (or Never).
Ask == {[pub |-> FALSE, exp |-> Never]} \cup [pub : {TRUE}, exp : Expiry]
IdleReq == [pc |-> "idle", ask |-> [pub |-> FALSE, exp |-> Never], ver |-> 0, bump |-> FALSE]
IdleOp == [op |-> "none", ver |-> 0]

VARIABLES
    pub, exp, ver, trashed,  \* the StoredFile row
    now,
    issued,                  \* every token ever handed out
    revoked,                 \* history: tokens whose share the owner has since changed or ended
    req,                     \* share requests between their read and their write
    op                       \* the trash/restore holding the recovery lock, and the version it read

vars == <<pub, exp, ver, trashed, now, issued, revoked, req, op>>

TypeOK ==
    /\ pub \in BOOLEAN /\ exp \in Expiry /\ ver \in 0..MaxVer /\ trashed \in BOOLEAN
    /\ now \in 0..MaxTime
    /\ issued \subseteq Token /\ revoked \subseteq issued
    /\ req \in [Req -> [pc : {"idle", "write"}, ask : Ask, ver : 0..MaxVer, bump : BOOLEAN]]
    /\ op \in [op : {"none", "trash", "restore"}, ver : 0..MaxVer]

Init ==
    /\ pub = FALSE /\ exp = Never /\ ver = 0 /\ trashed = FALSE /\ now = 0
    /\ issued = {} /\ revoked = {} /\ req = [r \in Req |-> IdleReq] /\ op = IdleOp

-----------------------------------------------------------------------------
\* The row is a live public share and the request asks for something else.
Changes(ask) == pub /\ (ask.pub # pub \/ ask.exp # exp)
Askable(ask) == ask.exp = Never \/ ask.exp > now      \* parse_public_expiry refuses the past

\* Write the row and answer with a token when the share has an expiry.
WriteShare(ask, newVer) ==
    /\ newVer <= MaxVer
    /\ pub' = ask.pub /\ exp' = ask.exp /\ ver' = newVer
    /\ issued' = IF ask.pub /\ ask.exp # Never THEN issued \cup {[ver |-> newVer, exp |-> ask.exp]} ELSE issued
    /\ revoked' = IF Changes(ask) THEN revoked \cup issued ELSE revoked
    /\ UNCHANGED <<trashed, now, op>>

\* Share, Unshare, ChangeExpiry and Reshare are one endpoint: POST /files/share/.
SetSharing(ask) ==
    /\ AtomicShare /\ ~trashed /\ Askable(ask)
    /\ WriteShare(ask, IF BumpOnChange /\ Changes(ask) THEN ver + 1 ELSE ver)
    /\ UNCHANGED req

Share          == ~pub /\ \E ask \in Ask : ask.pub /\ SetSharing(ask)
ChangeExpiry   == pub /\ \E ask \in Ask : ask.pub /\ SetSharing(ask)
Unshare        == pub /\ SetSharing([pub |-> FALSE, exp |-> Never])

ShareRead(r) ==
    /\ ~AtomicShare /\ ~trashed /\ req[r].pc = "idle"
    /\ \E ask \in Ask : Askable(ask) /\ req' = [req EXCEPT ![r] =
           [pc |-> "write", ask |-> ask, ver |-> ver, bump |-> BumpOnChange /\ Changes(ask)]]
    /\ UNCHANGED <<pub, exp, ver, trashed, now, issued, revoked, op>>

\* save(update_fields=...) writes by primary key, whatever happened meanwhile.
ShareWrite(r) ==
    /\ req[r].pc = "write"
    /\ WriteShare(req[r].ask, IF req[r].bump THEN req[r].ver + 1 ELSE ver)
    /\ req' = [req EXCEPT ![r] = IdleReq]

\* soft_delete() and restore(): make the file private and raise the version.
TrashRead ==
    /\ op.op = "none" /\ ~trashed /\ op' = [op |-> "trash", ver |-> ver]
    /\ UNCHANGED <<pub, exp, ver, trashed, now, issued, revoked, req>>
RestoreRead ==            \* staff may also run a restore on a live file, to repair it
    /\ op.op = "none" /\ op' = [op |-> "restore", ver |-> ver]
    /\ UNCHANGED <<pub, exp, ver, trashed, now, issued, revoked, req>>
RecoveryWrite ==
    /\ op.op # "none"
    /\ LET base == IF AtomicRecovery THEN ver ELSE op.ver
       IN base < MaxVer /\ ver' = base + 1
    /\ pub' = FALSE /\ exp' = Never
    /\ trashed' = (op.op = "trash")
    /\ revoked' = issued /\ op' = IdleOp
    /\ UNCHANGED <<now, issued, req>>

Tick == now < MaxTime /\ now' = now + 1 /\ UNCHANGED <<pub, exp, ver, trashed, issued, revoked, req, op>>

Next ==
    \/ Share \/ ChangeExpiry \/ Unshare
    \/ \E r \in Req : ShareRead(r) \/ ShareWrite(r)
    \/ TrashRead \/ RestoreRead \/ RecoveryWrite \/ Tick

Spec == Init /\ [][Next]_vars

-----------------------------------------------------------------------------
\* can_access_file() for someone who is not the owner.
AcceptsToken(t) == ~trashed /\ pub /\ exp # Never /\ now < exp /\ t.ver = ver /\ t.exp = exp
AcceptsPlainUrl == ~trashed /\ pub /\ exp = Never

\* A link whose share was changed, withdrawn or trashed never works again.
\* (While the owner shares the file with no expiry, everyone can open it anyway.)
RevokedLinkServesNothing == \A t \in revoked : ~AcceptsToken(t)

ExpiredLinkServesNothing == \A t \in issued : now >= t.exp => ~AcceptsToken(t)

NotSharedServesNothing ==
    (trashed \/ ~pub) => ~AcceptsPlainUrl /\ \A t \in issued : ~AcceptsToken(t)

\* Guards against a model (or fix) that is "safe" because no link ever works.
CurrentLinkWorks ==
    (~trashed /\ pub /\ exp # Never /\ now < exp) => \E t \in issued \ revoked : AcceptsToken(t)

=============================================================================
