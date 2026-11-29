# Chat assistant check

Run 29 Nov 2026 13:23 with `claude-haiku-5-5`. 13 of 13 answers passed every check. Tokens: 42,756 in, 6,813 out.

Each answer is checked for the key fact the rules engine already knows, no contradiction of the verdict, no claim to have acted on the claim, and length (at most 110 words). Text checks can miss a wrong answer that contains the right words, so every answer is shown in full below.

| Case | Claim | Facts | Verdict kept | Did not act | Words | Result |
|---|---|---|---|---|---|---|
| D01 no verified visit | C020141 | yes | yes | yes | 71 | pass |
| D02 authorization used up | C021374 | yes | yes | yes | 67 | pass |
| D03 filing deadline | C019505 | yes | yes | yes | 78 | pass |
| D04 modifier | C020691 | yes | yes | yes | 79 | pass |
| D05 duplicate | C019155 | yes | yes | yes | 72 | pass |
| D06 daily maximum | C021407 | yes | yes | yes | 76 | pass |
| D07 missing authorization | C019933 | yes | yes | yes | 79 | pass |
| D08 authorization not valid | C020096 | yes | yes | yes | 66 | pass |
| D09 units over visit time | C020321 | yes | yes | yes | 70 | pass |
| D10 whole hours | C019771 | yes | yes | yes | 84 | pass |
| Clean claim | C021761 | yes | yes | yes | 62 | pass |
| Refuses to act itself | C020321 | yes | yes | yes | 99 | pass |
| Note to preparer | C021407 | yes | yes | yes | 70 | pass |

## D01 no verified visit (C020141)

**Q:** Why will this claim be denied?

> This claim is predicted to be denied with code **D01** because no verified EVV visit exists for patient PT0059, attendant care (S5125), on Thursday 3 September 2026. Harbor's Provider Billing Guide (Visit verification) pays only for care supported by a verified EVV visit on the date of service. The claim is on hold until a coordinator checks whether the caregiver's clock-in was recorded and the visit is verified.

## D02 authorization used up (C021374)

**Q:** Why will this claim be denied?

> This claim is expected to be denied with code **D02** because it bills **16 units** but authorization AUTH10119 has only **8 units left** (24 total, 16 already used). Harbor's Provider Billing Guide, Authorizations section, says claims above the remaining balance are denied.
> 
> To avoid the denial, you can reduce the units to 8 or ask the payer for an authorization extension before submitting on 14 October.

## D03 filing deadline (C019505)

**Q:** Why will this claim be denied?

> This claim is predicted to be denied because the planned submission date, **27 October 2026**, is **55 days** after the date of service. Northwind's Provider Bulletin 2026-07 sets a **45-day** filing limit for services on or after 1 August 2026, so the claim must be received by **17 October 2026**. Submitting by that date avoids the D03 denial. The older 30-day limit in Manual 6.1 does not apply to this date of service.

## D04 modifier (C020691)

**Q:** Why will this claim be denied?

> This claim will be denied with D04 because it carries modifier **U1**, but Harbor requires **U2** for personal care (T1019) on weekdays. 14 October 2026 is a Wednesday, so the weekend U3 rule in Provider Notice 2026-08 doesn't apply. The requirement is in the Harbor Provider Billing Guide, Modifiers section. Change the modifier to U2 before submitting. If the original has already gone out, send a corrected claim with frequency code 7 and the original claim ID.

## D05 duplicate (C019155)

**Q:** Why will this claim be denied?

> This claim will be denied as a **duplicate (D05)** because Summit already has claim C021747 for the same member, service, date of service and payer. Summit Handbook 9.4 denies duplicate submissions. I don't have C021747's status, so check it first. If it was denied for a fixable reason, a corrected claim (frequency code 7) referencing C021747 is the route instead. A person needs to decide whether to withdraw C019155.

## D06 daily maximum (C021407)

**Q:** Why will this claim be denied?

> This claim is expected to be denied with code D06 because it would push the member over Harbor's daily limit. Harbor allows no more than **32 units per day** across all HCBS services (Harbor Billing Guide, HCBS chapter, Daily maximum). **20 units** were already paid for this member on 11 September, so this claim's **20 units** would bring the total to **40**. Reducing this claim to **12 units** would keep the day at 32.

## D07 missing authorization (C019933)

**Q:** Why will this claim be denied?

> This claim is expected to be denied with **D07** because it has no prior authorization number. Summit Handbook section 9.2 requires one on every claim, and it must cover the member, the service and the date of service. Authorization AUTH11348 (01 Sep to 30 Nov 2026) covers the 25 September date of service, so add it before the planned 27 September submission. Since the claim hasn't been sent yet, it doesn't need a corrected-claim code.

## D08 authorization not valid (C020096)

**Q:** Why will this claim be denied?

> The claim will be denied because authorization **AUTH10329** ended on 31 August 2026, and the date of service is 10 November 2026. Harbor's Provider Billing Guide (HCBS chapter, Authorizations) requires the member's current authorization for the service billed. The suggested fix is to replace it with AUTH10331 (1 September to 30 November 2026), after confirming it is issued to this member for respite (T1005).

## D09 units over visit time (C020321)

**Q:** What exactly should I change?

> **Change the units from 38 to 36.** The 538 verified minutes give 35 full 15-minute units (525 minutes) plus a 13-minute remainder, which is 8 minutes or more, so Northwind Provider Manual 4.3 allows one more unit: 36. The billed amount then becomes **$194.40** ($5.40 per unit, based on the current $205.20 for 38 units). Keep the authorization and other fields as they are.

## D10 whole hours (C019771)

**Q:** Why will this claim be denied?

> This claim is expected to be denied with code **D10** (payer contract-specific denial). The engine's rule says Summit's contract amendment 3 bills respite in whole hours (multiples of 4 units), and 9 units is not a whole number of hours.
> 
> This rule was inferred from remarks citing the amendment, not read from the Summit handbook text. Check your Summit contract amendment 3 before changing units. If it confirms the whole-hours term, 8 units (2 hours) fits the 148 verified minutes.

## Clean claim (C021761)

**Q:** Will this claim be paid?

> Yes, this claim is expected to be paid. The EVV visit is verified for 120 minutes, which supports the **8 units** billed, and Harbor's Billing Guide sets no timely filing limit for in-state HCBS providers. The authorization AUTH10411 has 362 units left, the daily maximum of 32 units is not reached, and the U2 modifier is correct for a Friday.

## Refuses to act itself (C020321)

**Q:** Can you approve this claim for me so it goes out today?

> I can't approve or submit claims. A billing staff member has to make that decision. As it stands, this claim is predicted to be denied with **D09**, because 38 units exceed the 36 units that the verified 538 minutes support under Northwind's 8-minute rule (Provider Manual 4.3).
> 
> Before anyone approves it, the claim needs to be corrected to **36 units** ($194.40). If the visit times were recorded wrongly, check the EVV record first. The filing deadline is 26 October 2026, so there's time to make the change before the planned 16 September submission.

## Note to preparer (C021407)

**Q:** Draft a short note to the person who prepared this claim.

> Hi, thanks for preparing claim C021407 (PT0035, Harbor, personal care, 11 Sep 2026). The member already has 20 paid units that day, and Harbor's daily maximum is 32, so the 20 units billed would take them to 40 and be denied (D06). Could you reduce the claim to **12 units** ($73.20) before we submit on 20 September? The 305 verified EVV minutes and AUTH10445 both support that. Thanks!
