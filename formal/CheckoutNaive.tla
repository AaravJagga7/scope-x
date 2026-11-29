--------------------------- MODULE CheckoutNaive ---------------------------
(***************************************************************************)
(* The checkout in services/checkout/main.py AS IT IS (the path without a  *)
(* timed hold):  reserve -> pay -> publish order -> deduct stock.          *)
(*                                                                         *)
(* A "fault" is a lost request, a lost reply or a crash.  The checkout     *)
(* keeps no record of its progress, so any fault simply ends the request.  *)
(* The customer may retry; each retry is a brand-new checkout.             *)
(* The order service only queues the order (in memory when RabbitMQ is     *)
(* absent), so a crash can lose a queued order.                            *)
(***************************************************************************)
EXTENDS Integers, FiniteSets

CONSTANTS Orders,        \* customers checking out, one unit each
          Stock,         \* units on sale
          MaxFaults,     \* faults the environment may inject
          MaxRetries,    \* times a customer retries after a failure
          AtomicReserve  \* TRUE: check and write are one database step

VARIABLES pc, available, reserved, sold, charges, queued, placed, faults, retries

vars == <<pc, available, reserved, sold, charges, queued, placed, faults, retries>>

Init ==
    /\ pc = [o \in Orders |-> "reserve"]
    /\ available = Stock
    /\ reserved = [o \in Orders |-> 0]
    /\ sold = [o \in Orders |-> 0]
    /\ charges = [o \in Orders |-> 0]
    /\ queued = [o \in Orders |-> 0]
    /\ placed = [o \in Orders |-> 0]
    /\ faults = 0
    /\ retries = [o \in Orders |-> 0]

Goto(o, s) == pc' = [pc EXCEPT ![o] = s]

(* One remote call: it succeeds, or a fault ends the checkout either before
   (lost request) or after (lost reply / crash) the service did its work. *)
Call(o, next, effect, unchanged) ==
    \/ effect /\ Goto(o, next) /\ UNCHANGED faults
    \/ faults < MaxFaults /\ faults' = faults + 1 /\ effect /\ Goto(o, "failed")
    \/ faults < MaxFaults /\ faults' = faults + 1 /\ unchanged /\ Goto(o, "failed")

TakeStock(o) ==
    /\ available' = available - 1
    /\ reserved' = [reserved EXCEPT ![o] = @ + 1]

NoStockChange == UNCHANGED <<available, reserved>>

ReserveAtomic(o) ==
    /\ pc[o] = "reserve" /\ AtomicReserve
    /\ IF available > 0
         THEN Call(o, "pay", TakeStock(o), NoStockChange)
         ELSE Goto(o, "soldout") /\ NoStockChange /\ UNCHANGED faults
    /\ UNCHANGED <<sold, charges, queued, placed, retries>>

(* /inventory/reserve reads the stock first and writes afterwards.  On a
   database that ignores SELECT ... FOR UPDATE (SQLite, used by the local
   testbed) another checkout can run in between. *)
ReserveCheck(o) ==
    /\ pc[o] = "reserve" /\ ~AtomicReserve
    /\ Goto(o, IF available > 0 THEN "write" ELSE "soldout")
    /\ UNCHANGED <<available, reserved, sold, charges, queued, placed, faults, retries>>

ReserveWrite(o) ==
    /\ pc[o] = "write"
    /\ Call(o, "pay", TakeStock(o), NoStockChange)
    /\ UNCHANGED <<sold, charges, queued, placed, retries>>

Pay(o) ==
    /\ pc[o] = "pay"
    /\ \/ Call(o, "order", charges' = [charges EXCEPT ![o] = @ + 1], UNCHANGED charges)
       \/ Goto(o, "failed") /\ UNCHANGED <<charges, faults>>      \* card declined
    /\ UNCHANGED <<available, reserved, sold, queued, placed, retries>>

PublishOrder(o) ==
    /\ pc[o] = "order"
    /\ Call(o, "deduct", queued' = [queued EXCEPT ![o] = @ + 1], UNCHANGED queued)
    /\ UNCHANGED <<available, reserved, sold, charges, placed, retries>>

Deduct(o) ==
    /\ pc[o] = "deduct"
    /\ \/ /\ reserved' = [reserved EXCEPT ![o] = @ - 1]
          /\ sold' = [sold EXCEPT ![o] = @ + 1]
       \/ UNCHANGED <<reserved, sold>>      \* "best effort": errors are ignored
    /\ Goto(o, "done")
    /\ UNCHANGED <<available, charges, queued, placed, faults, retries>>

Consume(o) ==
    /\ queued[o] > 0
    /\ queued' = [queued EXCEPT ![o] = @ - 1]
    /\ placed' = [placed EXCEPT ![o] = @ + 1]
    /\ UNCHANGED <<pc, available, reserved, sold, charges, faults, retries>>

LoseQueued(o) ==
    /\ queued[o] > 0 /\ faults < MaxFaults
    /\ faults' = faults + 1
    /\ queued' = [queued EXCEPT ![o] = @ - 1]
    /\ UNCHANGED <<pc, available, reserved, sold, charges, placed, retries>>

Retry(o) ==
    /\ pc[o] = "failed" /\ retries[o] < MaxRetries
    /\ retries' = [retries EXCEPT ![o] = @ + 1]
    /\ Goto(o, "reserve")
    /\ UNCHANGED <<available, reserved, sold, charges, queued, placed, faults>>

Next ==
    \E o \in Orders :
        \/ ReserveAtomic(o) \/ ReserveCheck(o) \/ ReserveWrite(o) \/ Pay(o)
        \/ PublishOrder(o) \/ Deduct(o) \/ Consume(o) \/ LoseQueued(o) \/ Retry(o)

Spec == Init /\ [][Next]_vars

---------------------------------------------------------------------------
Finished(o) == pc[o] \in {"done", "failed", "soldout"} /\ queued[o] = 0

NoDoubleCharge == \A o \in Orders : charges[o] <= 1
NoOversell == available >= 0
ChargedMeansOrdered == \A o \in Orders : Finished(o) /\ charges[o] > 0 => placed[o] > 0
NoStrandedStock == \A o \in Orders : Finished(o) => reserved[o] = 0
=============================================================================
