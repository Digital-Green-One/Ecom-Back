"""Writes for the google_workspace module live next to their feature: connection.py (OAuth and
tokens), calendars.py, todo.py, mail.py. Services own transaction.atomic; Google is never called
while a transaction that holds a claim is open (see mail.send_draft)."""
