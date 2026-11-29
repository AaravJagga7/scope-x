# Verified checkout (model checked)

| File | What it models |
|---|---|
| `CheckoutNaive.tla` | `/checkout` as originally written |
| `CheckoutSaga.tla` | `/checkout/saga` (`services/checkout/saga.py`) |

Run: `python scripts/run_model_check.py` (needs Java and `.tools/tla2tools.jar` from the
TLA+ releases page). Results go to `data/formal_summary.json`.
Code tests under injected faults: `pytest tests/test_checkout_saga.py`.

## What is and is not claimed
- TLC checks the **model** exhaustively, only for the small bounds listed in the script
  (for example 3 customers, 2 units, 3 faults, 2 late duplicate messages).
- It is **not a proof about the code**. The tests inject faults into the real services,
  which gives evidence, not proof. They found one race the model could not show,
  because the model treats each service step as indivisible.
- Liveness assumes faults eventually stop and the recovery worker keeps retrying.
- Not modelled: loss of a service's database, the timed-hold checkout path, and a
  refund or release that is permanently refused.
- The payment gateway is simulated. A real gateway must support idempotency keys.
