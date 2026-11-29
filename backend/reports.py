"""Reserved module. Intentionally has no router and no handlers.

Reports are computed by the Flutter client (AppData / ReportsScreen) from the
complete categories and transactions pages. Do NOT include this module in
main.include_router: an extra reporting route would add an ownership boundary
and a contract the frontend does not use.
"""