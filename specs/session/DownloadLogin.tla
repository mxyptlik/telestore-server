--------------------------- MODULE DownloadLogin ---------------------------
(***************************************************************************)
(* Who may use which Telegram login, and when it closes.                   *)
(*                                                                         *)
(* Models core/download_login.py and get_user_client() in                  *)
(* core/telegram_utils.py. There are two session files:                    *)
(*   transfer - uploads, deletes, backups; opened when needed              *)
(*   download - one connection shared by the downloads of one web process, *)
(*              closed after a quiet period                                *)
(* A file lock lets one process open a session file. The operating system  *)
(* frees it when the process dies.                                         *)
(*                                                                         *)
(* Separate = FALSE is the product without the download login: a large     *)
(* download opens the transfer login itself.                               *)
(* UseLock = FALSE drops the file lock (must fail).                        *)
(* Recheck = FALSE closes a quiet connection without checking again that   *)
(* no download has just borrowed it (must fail).                           *)
(***************************************************************************)
EXTENDS Naturals, FiniteSets

CONSTANTS Web, MaxUsers, Separate, UseLock, Recheck

Worker == "worker"
ASSUME Worker \notin Web /\ MaxUsers \in Nat \ {0}

VARIABLES
    dl,        \* web processes that have the download session open
    tr,        \* processes that have the transfer session open
    users,     \* downloads using the shared connection of each web process
    closing,   \* the quiet timer has fired and the close is about to run
    upload     \* one large upload: idle, waiting or running

vars == <<dl, tr, users, closing, upload>>

TypeOK ==
    /\ dl \subseteq Web /\ tr \subseteq Web \cup {Worker}
    /\ users \in [Web -> 0..MaxUsers] /\ closing \in [Web -> BOOLEAN]
    /\ upload \in {"idle", "waiting", "running"}

Init ==
    /\ dl = {} /\ tr = {} /\ users = [p \in Web |-> 0]
    /\ closing = [p \in Web |-> FALSE] /\ upload = "idle"

Free(openers) == UseLock => openers = {}

OpenDownloadLogin(p) ==
    /\ Separate /\ p \notin dl /\ users[p] = 0 /\ Free(dl)
    /\ dl' = dl \cup {p} /\ users' = [users EXCEPT ![p] = 1]
    /\ UNCHANGED <<tr, closing, upload>>

ShareConnection(p) ==
    /\ p \in dl /\ users[p] < MaxUsers
    /\ users' = [users EXCEPT ![p] = @ + 1]
    /\ UNCHANGED <<dl, tr, closing, upload>>

FinishShared(p) ==
    /\ users[p] > 0 /\ users' = [users EXCEPT ![p] = @ - 1]
    /\ UNCHANGED <<dl, tr, closing, upload>>

\* Without a usable download login, a download opens the transfer login.
OpenTransferForDownload(p) ==
    /\ ~Separate \/ dl \ {p} # {}
    /\ p \notin dl /\ p \notin tr /\ Free(tr)
    /\ tr' = tr \cup {p} /\ UNCHANGED <<dl, users, closing, upload>>

FinishTransferDownload(p) ==
    /\ p \in tr /\ tr' = tr \ {p} /\ UNCHANGED <<dl, users, closing, upload>>

QuietTimer(p) ==
    /\ p \in dl /\ users[p] = 0 /\ ~closing[p]
    /\ closing' = [closing EXCEPT ![p] = TRUE] /\ UNCHANGED <<dl, tr, users, upload>>

CloseQuiet(p) ==
    /\ closing[p] /\ closing' = [closing EXCEPT ![p] = FALSE]
    /\ dl' = IF Recheck /\ users[p] > 0 THEN dl ELSE dl \ {p}
    /\ UNCHANGED <<tr, users, upload>>

AskUpload ==
    /\ upload = "idle" /\ upload' = "waiting" /\ UNCHANGED <<dl, tr, users, closing>>

StartUpload ==
    /\ upload = "waiting" /\ Free(tr)
    /\ upload' = "running" /\ tr' = tr \cup {Worker} /\ UNCHANGED <<dl, users, closing>>

FinishUpload ==
    /\ upload = "running" /\ upload' = "idle" /\ tr' = tr \ {Worker}
    /\ UNCHANGED <<dl, users, closing>>

CrashWeb(p) ==
    /\ dl' = dl \ {p} /\ tr' = tr \ {p}
    /\ users' = [users EXCEPT ![p] = 0] /\ closing' = [closing EXCEPT ![p] = FALSE]
    /\ UNCHANGED upload

Next ==
    \/ AskUpload \/ StartUpload \/ FinishUpload
    \/ \E p \in Web :
        \/ OpenDownloadLogin(p) \/ ShareConnection(p) \/ FinishShared(p)
        \/ OpenTransferForDownload(p) \/ FinishTransferDownload(p)
        \/ QuietTimer(p) \/ CloseQuiet(p) \/ CrashWeb(p)

Spec == Init /\ [][Next]_vars /\ WF_vars(StartUpload)

\* INV-TGA-001
OneProcessPerLogin == Cardinality(dl) <= 1 /\ Cardinality(tr) <= 1
\* INV-DLD-003: a connection in use is never closed by the quiet timer.
SharedConnectionStaysOpen == \A p \in Web : users[p] > 0 => p \in dl
\* INV-DLD-004, for one web process
DownloadNeverBlocksUpload == upload = "waiting" => tr \cap Web = {}
WaitingUploadStarts == upload = "waiting" ~> upload = "running"
=============================================================================
