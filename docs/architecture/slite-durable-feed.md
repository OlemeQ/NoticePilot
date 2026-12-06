# S-Lite durable feeds

The loopback S-Lite service stores subscription state in a private SQLite database. It boots against a local foundation and validates snapshots before activating them. Tokens are issued at the provisioning boundary and protected when used for calendar delivery.

[Synthetic SQLite walkthrough](../INSTALL.md#optional-local-s-lite-sqlite-demo) · [Bridge](../../server/python/slite_feed_bridge.py)
