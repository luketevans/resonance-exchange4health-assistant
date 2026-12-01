# Rule drafting check

Run 01 Dec 2026 22:30 with `claude-sonnet-5-5`. 6 of 6 bulletins read correctly. Tokens: 15,902 in, 1,679 out (about $0.05).

Each bulletin's proposed updates are compared field by field with the expected change (payer, setting, first date of service, value). The two real bulletins are read against the rules as they were before them, so Claude must reproduce the change written by hand.

| Bulletin | Expected | Claude proposed | Result |
|---|---|---|---|
| Real: Northwind filing 30 to 45 days | filing_limit_days {'days': 45} from 2026-08-01 | filing_limit_days {'days': 45} from 2026-08-01 | pass |
| Real: Harbor weekend modifier U3 | required_modifier {'service_code': 'T1019', 'modifier': 'U3', 'applies_on': 'weekends'} from 2026-09-01 | required_modifier {'service_code': 'T1019', 'modifier': 'U3', 'applies_on': 'weekends'} from 2026-09-01 | pass |
| Real Northwind bulletin, already in the rules | no change | no change | pass |
| Made up: Summit filing 60 to 90 days | filing_limit_days {'days': 90} from 2026-10-01 | filing_limit_days {'days': 90} from 2026-10-01 | pass |
| Made up: Harbor daily maximum 32 to 28 | daily_max_units {'units': 28} from 2026-11-01 | daily_max_units {'units': 28} from 2026-11-01 | pass |
| Made up: Northwind care plan field (cannot be expressed) | no change, flag as needing a developer | no change; needs a developer: From 2026-12-01, every HCBS claim must include the member's current care plan reference number in the new CP field, and claims without a valid reference will be returned unprocessed. | pass |

**Questions raised for Real: Harbor weekend modifier U3:** The current rule requires U2 on T1019 for all days. Please make sure that rule applies only to weekdays from 2026-09-01, so weekend T1019 claims are not required to carry both U2 and U3.
