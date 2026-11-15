"""Mail parts of Scout (design subsystem-mail.md). Work package M5a: JMAP client and mail API.

- jmap.py: the JMAP protocol client. The transport is scout.egress.mail_jmap (CI check E-2).
- accounts.py: maps a Scout user to the JMAP accounts and keys (table ops.mail_accounts).
- service.py: mailbox, thread and message functions for the API.
- cli.py: the owner command that imports the JMAP keys of apply-config.sh.
"""
