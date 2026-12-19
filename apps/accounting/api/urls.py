from django.urls import path

from apps.accounting.api import views

urlpatterns = [
    path("accounting/accounts", views.AccountsView.as_view(), name="acct-accounts"),
    path(
        "accounting/accounts/<uuid:account_id>",
        views.AccountDetailView.as_view(),
        name="acct-account",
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
    path("accounting/reports/daily-cash", views.DailyCashView.as_view(), name="acct-cash"),
]
