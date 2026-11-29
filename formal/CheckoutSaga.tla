--------------------------- MODULE CheckoutSaga ----------------------------
(***************************************************************************)
(* The repaired checkout (services/checkout/saga.py):                      *)
(*   - every checkout has one idempotency key, so a retry resumes it;      *)
(*   - the orchestrator's step ("pc") is written to durable storage, so a  *)
(*     crash resumes from the same step;                                   *)
(*   - every service remembers what it did for a key and never does it     *)
(*     twice, even for a late or duplicated message;                       *)
(*   - the order is written durably before the stock is committed;         *)
(*   - a declined card or rejected order is undone (refund, release).      *)
(*                                                                         *)
(* A fault is a lost request, a lost reply or a crash: the service may or  *)
(* may not have done its work, and the orchestrator stays on the same step.*)
(* Setting Idempotent = FALSE removes the services' memory; TLC must then  *)
(* find a violation, which shows the properties can detect real bugs.      *)
(***************************************************************************)
EXTENDS Integers, FiniteSets

CONSTANTS Orders, Stock, MaxFaults, MaxLate, Idempotent

VARIABLES pc, available, stockState, held, sold, payState, charges, refunds,
          orderState, faults, late

vars == <<pc, available, stockState, held, sold, payState, charges, refunds,
          orderState, faults, late>>

Steps == {"reserve", "pay", "order", "commit", "refund", "release"}
Final == {"done", "aborted"}

Init ==
    /\ pc = [o \in Orders |-> "reserve"]
    /\ available = Stock
    /\ stockState = [o \in Orders |-> "none"]  \* none held sold released rejected
    /\ held = [o \in Orders |-> 0]
    /\ sold = [o \in Orders |-> 0]
    /\ payState = [o \in Orders |-> "none"]    \* none ok declined refunded
    /\ charges = [o \in Orders |-> 0]
    /\ refunds = [o \in Orders |-> 0]
    /\ orderState = [o \in Orders |-> "none"]  \* none created rejected
    /\ faults = 0
    /\ late = 0

stockVars == <<available, stockState, held, sold>>
payVars == <<payState, charges, refunds>>

(* ---- what each service does when a request for key o reaches it ---- *)
Reserve(o) ==
    /\ IF Idempotent /\ stockState[o] # "none"
         THEN UNCHANGED stockVars
         ELSE IF available > 0
           THEN /\ available' = available - 1
                /\ held' = [held EXCEPT ![o] = @ + 1]
                /\ stockState' = [stockState EXCEPT ![o] = "held"]
                /\ UNCHANGED sold
           ELSE /\ stockState' = [stockState EXCEPT ![o] = "rejected"]
                /\ UNCHANGED <<available, held, sold>>
    /\ UNCHANGED <<payVars, orderState>>

Charge(o) ==
    /\ IF Idempotent /\ payState[o] # "none"
         THEN UNCHANGED payVars
         ELSE \/ /\ payState' = [payState EXCEPT ![o] = "ok"]
                 /\ charges' = [charges EXCEPT ![o] = @ + 1]
                 /\ UNCHANGED refunds
              \/ /\ payState' = [payState EXCEPT ![o] = "declined"]
                 /\ UNCHANGED <<charges, refunds>>
    /\ UNCHANGED <<stockVars, orderState>>

PlaceOrder(o) ==
    /\ IF Idempotent /\ orderState[o] # "none"
         THEN UNCHANGED orderState
         ELSE \E r \in {"created", "rejected"} : orderState' = [orderState EXCEPT ![o] = r]
    /\ UNCHANGED <<stockVars, payVars>>

Commit(o) ==
    /\ IF stockState[o] = "held"
         THEN /\ held' = [held EXCEPT ![o] = @ - 1]
              /\ sold' = [sold EXCEPT ![o] = @ + 1]
              /\ stockState' = [stockState EXCEPT ![o] = "sold"]
              /\ UNCHANGED available
         ELSE UNCHANGED stockVars
    /\ UNCHANGED <<payVars, orderState>>

Refund(o) ==
    /\ IF payState[o] = "ok"
         THEN /\ payState' = [payState EXCEPT ![o] = "refunded"]
              /\ refunds' = [refunds EXCEPT ![o] = @ + 1]
              /\ UNCHANGED charges
         ELSE UNCHANGED payVars
    /\ UNCHANGED <<stockVars, orderState>>

Release(o) ==
    /\ IF stockState[o] = "held"
         THEN /\ held' = [held EXCEPT ![o] = @ - 1]
              /\ available' = available + 1
              /\ stockState' = [stockState EXCEPT ![o] = "released"]
              /\ UNCHANGED sold
         ELSE UNCHANGED stockVars
    /\ UNCHANGED <<payVars, orderState>>

Apply(s, o) ==
    CASE s = "reserve" -> Reserve(o)
      [] s = "pay"     -> Charge(o)
      [] s = "order"   -> PlaceOrder(o)
      [] s = "commit"  -> Commit(o)
      [] s = "refund"  -> Refund(o)
      [] s = "release" -> Release(o)

(* The next step, decided from what the service recorded for this key. *)
After(s, o) ==
    CASE s = "reserve" -> IF stockState'[o] = "held" THEN "pay" ELSE "aborted"
      [] s = "pay"     -> IF payState'[o] = "ok" THEN "order" ELSE "release"
      [] s = "order"   -> IF orderState'[o] = "created" THEN "commit" ELSE "refund"
      [] s = "commit"  -> "done"
      [] s = "refund"  -> "release"
      [] s = "release" -> "aborted"

(* ---- orchestrator ---- *)
Step(o) ==                              \* request and reply both arrive
    /\ pc[o] \in Steps
    /\ Apply(pc[o], o)
    /\ pc' = [pc EXCEPT ![o] = After(pc[o], o)]
    /\ UNCHANGED <<faults, late>>

LostReply(o) ==                         \* work done, orchestrator never hears
    /\ pc[o] \in Steps /\ faults < MaxFaults
    /\ Apply(pc[o], o)
    /\ faults' = faults + 1
    /\ UNCHANGED <<pc, late>>

LostRequest(o) ==                       \* nothing happens
    /\ pc[o] \in Steps /\ faults < MaxFaults
    /\ faults' = faults + 1
    /\ UNCHANGED <<pc, stockVars, payVars, orderState, late>>

(* Steps this checkout has already gone past, whose messages may still be in
   flight.  Compensations are only ever sent after a definite answer. *)
Sent(o) ==
       (IF stockState[o] # "none" THEN {"reserve"} ELSE {})
  \cup (IF payState[o] # "none" THEN {"pay"} ELSE {})
  \cup (IF orderState[o] # "none" THEN {"order"} ELSE {})
  \cup (IF stockState[o] = "sold" THEN {"commit"} ELSE {})
  \cup (IF payState[o] = "refunded" THEN {"refund"} ELSE {})
  \cup (IF stockState[o] = "released" THEN {"release"} ELSE {})

LateDuplicate(o) ==
    /\ late < MaxLate
    /\ \E s \in Sent(o) : Apply(s, o)
    /\ late' = late + 1
    /\ UNCHANGED <<pc, faults>>

Next == \E o \in Orders : Step(o) \/ LostReply(o) \/ LostRequest(o) \/ LateDuplicate(o)

(* Fairness: the recovery worker keeps retrying unfinished checkouts. *)
Spec == Init /\ [][Next]_vars /\ \A o \in Orders : WF_vars(Step(o))

---------------------------------------------------------------------------
NoDoubleCharge == \A o \in Orders : charges[o] <= 1
NoOversell == available >= 0
StockConserved ==
    LET Sum(f) == LET RECURSIVE S(_)
                      S(D) == IF D = {} THEN 0
                              ELSE LET x == CHOOSE x \in D : TRUE IN f[x] + S(D \ {x})
                  IN S(Orders)
    IN available + Sum(held) + Sum(sold) = Stock
DoneIsComplete ==
    \A o \in Orders : pc[o] = "done" =>
        /\ charges[o] = 1 /\ refunds[o] = 0
        /\ orderState[o] = "created" /\ held[o] = 0 /\ sold[o] = 1
AbortedIsClean ==
    \A o \in Orders : pc[o] = "aborted" =>
        /\ charges[o] = refunds[o]
        /\ orderState[o] # "created" /\ held[o] = 0 /\ sold[o] = 0

(* Expected to be violated: shows the outcomes above are actually reachable. *)
NeverDone == \A o \in Orders : pc[o] # "done"
NeverAborted == \A o \in Orders : pc[o] # "aborted"

(* Liveness: every checkout eventually finishes one way or the other. *)
EveryCheckoutSettles == \A o \in Orders : <>(pc[o] \in Final)
=============================================================================
