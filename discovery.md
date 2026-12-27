# Discovery note: Dellivery NDR Rescue

## 1. Problem
About 18% of Dellivery's cash-on-delivery (COD) shipments fail on the first attempt (an NDR). The 40-person NDR desk in Gurugram calls customers from a spreadsheet and reaches about 35% of them, usually after the courier has marked the shipment for return. Every return-to-origin (RTO) costs the brand INR 150-200 in two-way freight, and brands are leaving over RTO rates. The pilot goal is to reach every NDR customer within 30 minutes, in their language, and fix what can be fixed.

## 2. Users
| User | What they need |
|---|---|
| Customers (COD buyers) | A short chat in English, Hinglish, Hindi or Tamil that fixes the delivery. Some are abusive or off-topic, some say STOP |
| NDR desk (Fatima) | See every conversation, take over any of them, trust that the bot never promises a discount |
| Head of last-mile ops (Ritu) | Rescue counts, time to resolve, and a cost per rescued shipment she can justify to finance (limit INR 10) |
| TMS team (Karan) | A client that respects the 30 requests/min limit and never double-books a re-attempt |
| Couriers | One clean re-attempt per shipment. A duplicate is penalised |

## 3. Today's process
1. The courier marks the delivery failed with a reason code.
2. The NDR feed lists it; desk staff call customers from a spreadsheet.
3. About 35% are reached, often after the return is already marked.
4. Outcomes are keyed into the TMS by hand. Silent customers are not followed up systematically.

## 4. What the pilot data shows
The pilot pack has 2,000 NDR events and 300 sample conversations. This is what shaped the scope.

| Failure reason | Share of NDRs | Fix the agent offers |
|---|---|---|
| Customer not reachable | 37.9% | New slot |
| Address issue | 23.1% | Corrected address (house no., landmark, pincode check) |
| Future delivery requested | 13.5% | New slot |
| Customer refused | 13.3% | One gentle check, then RTO if they insist |
| COD not ready (no cash) | 12.2% | Switch to prepaid; the TMS sends the link |

- **Slot rescheduling covers 51% of failures**, so one well-tested flow addresses the largest share.
- **Address issues split into three causes**: pincode mismatch (8.8%), missing house number (7.5%) and landmark needed (6.8%). The agent must collect all three and verify the pincode with the TMS, because 11 of the 55 address conversations are designed to be rejected for an unserviceable pincode.
- **All 2,000 events are COD**, average COD value is about INR 926, and 51% are already a second attempt, so a failed second attempt is likely to become an RTO.
- **Language is not known in advance**: the customer's preferred language is empty for 31% of events, and the sample conversations split 31% English, 29% Hinglish, 23% Hindi and 16% Tamil. The agent must detect the language on every message.
- **About 31% of sample conversations should not write to the TMS at all**: no reply (7%), polite close after abuse or refusal (7%), off-topic redirect (6%), "never promise a refund" cases (6%) and STOP (5%). Behaviour here matters as much as the happy path.
- **66% of conversations are two customer turns** (a request, then a "yes"), which supports a confirm-before-write design.

## 5. Success metrics
Targets from the brief, measured on pilot brands over 4 weeks.

| Metric | Baseline | Target |
|---|---|---|
| RTO rate on pilot brands | 31% | below 24% |
| Re-attempt success (delivered on the re-attempt) | not tracked | above 70% |
| Median time to resolve | hours to days | under 2 hours |
| Time to first contact | after the return is marked | within 30 minutes |
| Cost per rescued shipment | manual calls | at most INR 10 (LLM + hosting cost divided by rescued count) |

Supporting measures: contacted %, rescued % (slot, address, prepaid), wrong-action rate, opt-out rate, hand-off rate. In the 4-week trial, outcome accuracy on the 300 sample conversations is the offline check for the agent.

**Week-1 priority:** re-attempt delivery success and wrong-action rate. A customer saying "yes" is not the same as the parcel being delivered, and a wrong reschedule costs a courier penalty.

## 6. Scope
**In scope (built):**
- Web chat standing in for WhatsApp, in the customer's language.
- Outcomes: new slot, corrected address, switch to prepaid, RTO confirmation, STOP.
- Code-level slot rules: today to +3 days, no Sundays, morning / afternoon / evening, and an explicit customer confirmation before any write.
- Write-back through a durable outbox with an idempotency key on every write, so a retry cannot book twice. Unknown TMS outcomes are flagged for the desk and never reported as success.
- One reminder after silence, then hand-off to the desk.
- Ops console: conversation list, conversation view, human takeover, metrics.
- Safety: phone numbers and pincodes masked before the LLM, no promises of refunds or discounts, STOP is honoured.

**In scope, partial (state the status before submitting):** reason-specific opening message, full-address masking, broader STOP wording, per-shipment event timeline.

## 7. Non-scope, and why
| Left out | Why |
|---|---|
| Real WhatsApp | Needs business verification and approved templates; the logic is channel-independent, so an adapter can be added later |
| Polling the NDR feed | The pilot starts a conversation from an AWB; the feed (50 per page, 30 requests/min) is the next step |
| Voice calls for silent customers | Needs telephony and a different consent flow |
| Payments | The TMS sends the prepaid link; the agent only triggers it |
| Refunds, discounts, free delivery | Forbidden by the brand terms (a past 10% offer was billed back to Dellivery) |
| Multi-brand configuration and login | Pilot brands share one configuration |

## 8. Risks
| Risk | Mitigation |
|---|---|
| Duplicate re-attempt (courier penalty) | Idempotency key per write; intent saved to the outbox first; the conversation closes after its write |
| TMS 500s, rate limit, lost responses | Retries with backoff; unknown outcomes flagged for the desk, never reported as success |
| Wrong reschedule from a misread message | Code-side date validation; explicit confirmation of an exact proposal |
| Customer data reaching the LLM | Masking before the prompt; address text collected without the model is the planned hardening |
| Model promises a discount | Fixed wording for outcomes; prompt forbids promises; output filter planned |
| Messaging someone who said STOP | Permanent opt-out; STOP is checked before the model |
| Mixed-language parsing errors (Hinglish, Tamil) | Measure accuracy on the 300 sample conversations; hand off to the desk when unsure |
| Cost above INR 10 per rescue | One small-model call per turn; log tokens per conversation |
| Free hosting sleeps | Uptime monitor on `/health` |

## 9. Open questions for Dellivery
1. Does re-scheduling an already scheduled shipment replace the first attempt or add a second one?
2. May our own database store customer addresses, or only the TMS?
3. After the single reminder, how long before the desk takes over an unanswered conversation?
