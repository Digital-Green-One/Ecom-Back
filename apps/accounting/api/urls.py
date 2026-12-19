from django.urls import path

from apps.accounting.api import report_views, rule_views, views

urlpatterns = [
    path("accounting/accounts", views.AccountsView.as_view(), name="acct-accounts"),
    path(
        "accounting/accounts/<uuid:account_id>",
        views.AccountDetailView.as_view(),
        name="acct-account",
    ),
    path("accounting/fiscal-years", views.FiscalYearsView.as_view(), name="acct-fy"),
    path(
        "accounting/fiscal-years/<uuid:year_id>/close",
        views.FiscalYearCloseView.as_view(),
        name="acct-fy-close",
    ),
    path(
        "accounting/fiscal-years/<uuid:year_id>/reopen",
        views.FiscalYearReopenView.as_view(),
        name="acct-fy-reopen",
    ),
    path(
        "accounting/periods/<uuid:period_id>/close",
        views.PeriodCloseView.as_view(),
        name="acct-period-close",
    ),
    path(
        "accounting/periods/<uuid:period_id>/reopen",
        views.PeriodReopenView.as_view(),
        name="acct-period-reopen",
    ),
    path(
        "accounting/periods/<uuid:period_id>/lock",
        views.PeriodLockView.as_view(),
        name="acct-period-lock",
    ),
    path("accounting/tax-codes", views.TaxCodesView.as_view(), name="acct-tax-codes"),
    path(
        "accounting/tax-codes/<uuid:tax_code_id>",
        views.TaxCodeDetailView.as_view(),
        name="acct-tax-code",
    ),
    path("accounting/reports/vat-return", views.VatReturnView.as_view(), name="acct-vat"),
    path(
        "accounting/reports/vat-return.csv", views.VatReturnCsvView.as_view(), name="acct-vat-csv"
    ),
    path("accounting/posting-rules", rule_views.PostingRulesView.as_view(), name="acct-rules"),
    path(
        "accounting/posting-rules/schema",
        rule_views.RuleSchemaView.as_view(),
        name="acct-rules-schema",
    ),
    path(
        "accounting/posting-rules/preview",
        rule_views.RulePreviewView.as_view(),
        name="acct-rules-preview",
    ),
    path(
        "accounting/posting-rules/<str:rule_key>",
        rule_views.PostingRuleDetailView.as_view(),
        name="acct-rule",
    ),
    path("accounting/entries", views.EntriesView.as_view(), name="acct-entries"),
    path(
        "accounting/entries/<uuid:entry_id>/reversal",
        views.ReversalView.as_view(),
        name="acct-reverse",
    ),
    path("accounting/vendors", views.VendorsView.as_view(), name="acct-vendors"),
    path("accounting/expenses", views.ExpensesView.as_view(), name="acct-expenses"),
    path("accounting/purchases", views.PurchasesView.as_view(), name="acct-purchases"),
    path("accounting/employees", views.EmployeesView.as_view(), name="acct-employees"),
    path(
        "accounting/employees/<uuid:employee_id>",
        views.EmployeeDetailView.as_view(),
        name="acct-employee",
    ),
    path("accounting/payroll-runs", views.PayrollView.as_view(), name="acct-payroll"),
    path("accounting/reports/trial-balance", views.TrialBalanceView.as_view(), name="acct-trial"),
    path("accounting/reports/profit-loss", views.ProfitLossView.as_view(), name="acct-pnl"),
    path(
        "accounting/reports/general-ledger",
        report_views.GeneralLedgerView.as_view(),
        name="acct-general-ledger",
    ),
    path(
        "accounting/reports/balance-sheet",
        report_views.BalanceSheetView.as_view(),
        name="acct-balance-sheet",
    ),
    path("accounting/reports/daily-cash", views.DailyCashView.as_view(), name="acct-cash"),
]
