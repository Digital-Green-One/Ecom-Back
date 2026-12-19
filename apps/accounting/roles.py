"""System roles: a stable name for the ledger account each automatic posting needs, so a posting
asks for "the receivable account" instead of hard-coding code 1100. A role maps to at most one
account (`Account.system_role` is unique); a role without its own account falls back to another
(`FALLBACKS`), e.g. card-terminal clearing shares the gateway clearing account by default.
"""

CASH = "cash"
GATEWAY_CLEARING = "gateway_clearing"
CARD_CLEARING = "card_clearing"
PAYOUT_CLEARING = "payout_clearing"
RECEIVABLE = "receivable"
INVENTORY = "inventory"
VAT_RECEIVABLE = "vat_receivable"
PAYABLE = "payable"
SALARIES_PAYABLE = "salaries_payable"
DEDUCTIONS_PAYABLE = "deductions_payable"
WALLET_LIABILITY = "wallet_liability"
VAT_PAYABLE = "vat_payable"
OWNER_EQUITY = "owner_equity"
RETAINED_EARNINGS = "retained_earnings"
SALES_REVENUE = "sales_revenue"
SALES_RETURNS = "sales_returns"
COGS = "cogs"
SALARY_EXPENSE = "salary_expense"
PAYROLL_EXPENSE = SALARY_EXPENSE  # alias: the payroll run expenses salaries

ROLES = (
    CASH,
    GATEWAY_CLEARING,
    CARD_CLEARING,
    PAYOUT_CLEARING,
    RECEIVABLE,
    INVENTORY,
    VAT_RECEIVABLE,
    PAYABLE,
    SALARIES_PAYABLE,
    DEDUCTIONS_PAYABLE,
    WALLET_LIABILITY,
    VAT_PAYABLE,
    OWNER_EQUITY,
    RETAINED_EARNINGS,
    SALES_REVENUE,
    SALES_RETURNS,
    COGS,
    SALARY_EXPENSE,
)
FALLBACKS = {CARD_CLEARING: GATEWAY_CLEARING, PAYOUT_CLEARING: CASH}

# Roles the seeded chart fills for the codes the platform has always used.
CODE_ROLES = {
    "1010": CASH,
    "1020": GATEWAY_CLEARING,
    "1100": RECEIVABLE,
    "1200": INVENTORY,
    "2000": PAYABLE,
    "2100": SALARIES_PAYABLE,
    "2110": DEDUCTIONS_PAYABLE,
    "2300": WALLET_LIABILITY,
    "3000": OWNER_EQUITY,
    "4000": SALES_REVENUE,
    "4100": SALES_RETURNS,
    "5000": COGS,
    "5100": SALARY_EXPENSE,
}
NORMAL_SIDE = {
    "asset": "debit",
    "expense": "debit",
    "liability": "credit",
    "equity": "credit",
    "revenue": "credit",
}
