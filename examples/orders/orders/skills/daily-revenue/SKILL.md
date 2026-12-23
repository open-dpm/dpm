---
name: daily-revenue
description: Calculate daily order revenue and average order value from the orders product. Use for questions about sales, revenue or order volume by day.
metadata:
  dpm-fields: order_id total_amount currency placed_at status
---

# Daily revenue

1. Select the period by `placed_at`. It is in UTC; ask which time zone defines a business day.
2. Exclude orders with `status` equal to `cancelled`. Count rows with an empty `status` separately and mention them.
3. Group by day and `currency`. Never add amounts in different currencies.
4. Revenue is the sum of `total_amount`. Average order value is revenue divided by the number of distinct `order_id` values.

State the period, the time zone and the number of excluded orders with the result. Refunds are not part of this product, so do not call the result net revenue.
