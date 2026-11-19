---
name: stock-liquidity
description: Check quoted spreads, activity and estimated execution costs for selected instruments.
---

# 流動性與成本檢查

Use supplied quotes and volume data with timestamps, currency and trading session. Distinguish quoted spread, turnover, dollar volume and actual fund flows. Check whether the proposed deployment is material relative to observed activity. Label any impact estimate as a model with explicit assumptions; do not imply full order-book depth from a top-of-book quote. Missing or stale liquidity observations become a specific deployment limitation. Return instrument feasibility and cost evidence; the central risk policy chooses allocation size and no order is executed by this skill.

Use within the shared Earlywinter investment contract. The runtime supplies eligible evidence, instruments, action schema and policy; this module grants no new tool, network, credential or transaction permissions.

