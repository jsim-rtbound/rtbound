# The analysis behind `rtbound check`

All times are in microseconds. One CPU, preemptive fixed priorities (FIFO within a priority), synchronous message passing.

## QNX rules that change the classic analysis

| rule (QNX 8.0 kernel behaviour) | consequence for timing |
|---|---|
| A receive thread runs at the sender's priority (priority inheritance) | server work done for client *i* runs at *i*'s priority and belongs to *i*'s demand |
| When a higher-priority client becomes SEND-blocked and all receive threads are busy, the busy thread is raised | a long request of a **low** client can run at **high** priority, which blocks every thread in between, including threads that never call that server |
| `_NTO_CHF_FIXED_PRIORITY` suppresses inheritance | a high client waits at the server's (low) priority, and mid-priority clients run ahead of it: priority inversion by design |
| Receive queues are ordered by sender priority | at most one lower request is ahead of you per busy thread |
| Nested `MsgSend()` from a handler carries the handler's current priority | a raise follows the chain; a fixed server in the chain caps it |

## Symbols for client *i*

* *p* = priority, *T* = period, *D* = deadline (default *T*), *C* = own WCET.
* **floor** = the lowest fixed server priority below *p* reachable from *i*'s calls, nested calls included. While *i* waits there, the CPU may run anything at or above that level.
* **θ** = min(*p*, floor): the level that *i*'s job effectively competes at.
* **E** = *C* + all server work done for one job of *i* (nested included).

## Blocking B

Inheriting servers that can be raised to ≥ θ while *i*'s window is open are those reached at priority ≥ θ by a request of some client with priority ≥ θ, and that have more users than receive threads.

For every client *k* that cannot run during the window (priority < θ), add **one** in-flight request:

* its whole chain, if the chain touches a raisable server (`inherit`: the request is pushed through at high priority), or
* only its work at ≥ θ, if it sits on a fixed server above θ (`fixed`).

For clients *k* that can run (priority ≥ θ) but sent a request that travelled below θ through a low fixed server, add that request once if it can be raised on a raisable server (`raised`).

## Interference I

For every client *j* that can run in *i*'s window (priority ≥ θ), with *C_j* = *j*'s work at ≥ θ:

  I = Σ ⌈(R + J_j) / T_j⌉ · C_j

* *j* above *p*: ordinary preemption. Release jitter J_j = R_j − C_j if *j* can stall below θ and still have work at ≥ θ afterwards (self-suspension), else 0.
* *j* between θ and *p*: **inversion**, *j* runs while *i* waits at the fixed floor. J_j = D_j − C_j, which assumes *j* meets its deadline; rtbound checks the assumption afterwards and marks *i* unbounded if it does not hold.

## Fixed point

  R⁰ = E + B,  Rⁿ⁺¹ = E + B + I(Rⁿ)

iterated until it stops changing (the bound) or exceeds 20 · max(D, T) (reported as `unbounded`).

## The replay

`rtbound/sim.py` is an independent discrete-event implementation of the same five rules. It runs every client's job with randomised release offsets (`--runs`, default 300 phasings) and records the worst response time. It never proves anything. It shows that a bound is reached (a witness) and it is the reference for the soundness sweep in `tests/test_rtbound.py`. No replay may exceed a bound.

## Verdicts

* `meets`: bound ≤ D.
* `MISSES (replayed)`: the replay found a schedule that misses D.
* `NOT GUARANTEED`: bound > D, but no replayed schedule missed. The miss may need a rarer phasing, or the bound may be pessimistic. Either way the deadline is not proven.
