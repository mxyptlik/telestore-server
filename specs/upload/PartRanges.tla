------------------------------ MODULE PartRanges ------------------------------
(***************************************************************************)
(* The read path of Stage 2: a byte range of a split file is served by     *)
(* streaming, part by part, an offset download inside each part message.   *)
(* This spec checks the arithmetic exhaustively for every file size up to  *)
(* MaxSize, every part size up to MaxPartSize and every inclusive range.   *)
(* It mirrors files/parts/layout.py (layout + plan_range).                 *)
(***************************************************************************)
EXTENDS Naturals, Sequences

CONSTANTS MaxSize, MaxPartSize

VARIABLE done
Init == done = FALSE
Next == UNCHANGED done
Spec == Init /\ [][Next]_done

Min(a, b) == IF a < b THEN a ELSE b
Max(a, b) == IF a > b THEN a ELSE b

NumParts(size, ps) == (size + ps - 1) \div ps
POff(i, ps) == i * ps
PSize(i, size, ps) == Min(ps, size - i * ps)

\* plan_range: (part index, offset inside the part, length) per part touched.
Segment(i, size, ps, s, e) ==
    LET lo == Max(s, POff(i, ps))
        hi == Min(e, POff(i, ps) + PSize(i, size, ps) - 1)
    IN <<i, lo - POff(i, ps), hi - lo + 1>>

Plan(size, ps, s, e) ==
    [k \in 1..((e \div ps) - (s \div ps) + 1) |-> Segment((s \div ps) + k - 1, size, ps, s, e)]

\* The byte positions a segment streams: offset download inside one message.
SegBytes(seg, ps) == [k \in 1..seg[3] |-> POff(seg[1], ps) + seg[2] + k - 1]

RECURSIVE Concat(_, _)
Concat(plan, ps) ==
    IF plan = <<>> THEN <<>>
    ELSE SegBytes(Head(plan), ps) \o Concat(Tail(plan), ps)

Slice(s, e) == [k \in 1..(e - s + 1) |-> s + k - 1]

Cases == {<<size, ps, s, e>> \in (1..MaxSize) \X (1..MaxPartSize) \X (0..(MaxSize - 1)) \X (0..(MaxSize - 1)) :
            s <= e /\ e < size}

\* INV-PRT-002: the layout tiles the file: first part at 0, each part starts
\* where the previous ends, every part is non-empty and the sizes sum to size.
LayoutTiles ==
    \A size \in 1..MaxSize, ps \in 1..MaxPartSize :
        LET n == NumParts(size, ps) IN
        /\ n >= 1
        /\ POff(0, ps) = 0
        /\ \A i \in 0..(n - 1) : PSize(i, size, ps) \in 1..ps
        /\ \A i \in 0..(n - 2) : POff(i, ps) + PSize(i, size, ps) = POff(i + 1, ps)
        /\ POff(n - 1, ps) + PSize(n - 1, size, ps) = size

\* INV-PRT-005: the concatenated part downloads equal the requested slice,
\* and every segment stays inside its own part.
ServedEqualsSlice ==
    \A c \in Cases :
        LET size == c[1] ps == c[2] s == c[3] e == c[4]
            plan == Plan(size, ps, s, e)
        IN /\ Concat(plan, ps) = Slice(s, e)
           /\ \A k \in 1..Len(plan) :
                /\ plan[k][3] >= 1
                /\ plan[k][2] + plan[k][3] <= PSize(plan[k][1], size, ps)

\* INV-PRT-008: a one-part file is served by exactly one offset download of
\* the same range, which is the legacy single-message request.
SinglePartIsIdentity ==
    \A c \in Cases :
        LET size == c[1] ps == c[2] s == c[3] e == c[4] IN
        ps >= size => Plan(size, ps, s, e) = <<<<0, s, e - s + 1>>>>

Correct == LayoutTiles /\ ServedEqualsSlice /\ SinglePartIsIdentity
================================================================================
