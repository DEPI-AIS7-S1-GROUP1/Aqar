# Plan comparison write-up: outline (S2-M5-07)

Target file: `docs/writeup/plan-comparison.md`, done Thu 10 Dec. This outline has no numbers on purpose.

## Rule for every number
No number is typed by hand. A script `scripts/generate_plan_comparison.py` (to write) calls the same calculator the API uses (`app/finance`) with the unit data and the persona, and fills a template. The checks are:
1. Every figure in the document appears in the script output (a test greps the markdown against the output).
2. The same call through `GET /api/v1/listings/{id}/plans` and `/compare` on the live URL gives the same figures.
3. Unknown stays unknown (`None`), written as "not available", never as 0.

## Sections
1. **Question.** Which installment plan is cheaper in today's money for this buyer, and can they afford it.
2. **The two units.** Chosen from our real sheet (`source_url`, `collected_at`); pick two with different plan shapes (for example long installments with small down payment vs shorter plan with larger down payment). Say why these two. No developer or broker personal data.
3. **Plan A and Plan B tables.** Down payment, each installment block, delivery and any maintenance deposit, from calculator output. Show total nominal paid.
4. **NPV at a stated rate.** State the annual discount rate and the monthly convention (effective monthly, see `docs/calculator-reference/README.md`). Table: nominal total, NPV, difference. Add a sensitivity row at two other rates to show when the ranking flips.
5. **Affordability for one persona.** A fake persona (budget, down payment, monthly capacity). Show each plan's state (`fit`, `tight`, `not_fit`, `unknown`) and the reason the calculator returns.
6. **What the customer should notice.** Cheaper on NPV is not always the one that fits the monthly budget; down payment size; delivery date risk; what is unknown in our data.
7. **Limits.** The discount rate is an assumption; data is manually collected; this is not financial advice.
8. **Reproduce.** The exact commands to regenerate the numbers.
