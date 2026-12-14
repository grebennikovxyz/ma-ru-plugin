# Ma-Ru mail reliability and inbox workflows Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal** Keep owner permissions and message identity intact through interruptions, then reduce the work required to handle real conversations and recurring mail.

**Architecture** Extend the existing mailbox functions and SQLite state. Keep MCP and n8n clients on the same contracts. Model-assisted summaries and style matching use the user's agent and the existing permissions. No new mail credentials or remote processing service.

**Tech stack** Python 3.13, IMAPClient, SQLite, MCP, TypeScript, n8n.

## Acceptance checks

- [x] Delivery and cleanup. Reproduce a failed draft APPEND, hidden reply recipients, mid-operation permission changes and a duplicate queue edit in isolated delivery tests. Update outbox.py, delivery.py and removal.py to preserve the last usable version, check the full envelope, revalidate each irreversible operation and deduplicate before stopping a send. Check reply-all, selective forwarding and stopped-copy retention using synthetic MIME data.
- [x] Background cleanup. Cover a protected item waiting for classification, ambiguous Sent, a late invoice in the subject, interrupted moves, stale quota snapshots and a lost socket. Change lazy_mail.py, lazy_worker.py, lazy_store.py and lazy_codex.py. Require zero protected model inputs, zero post-pause deletes and zero renewed capacity after a reached limit. Run the lazy tests.
- [x] Setup and automation. Cover fresh/upgrade profiles, offline CLI errors, consent and missing n8n automatic settings. Keep local connection available. Add a polling trigger that retains receipts across retries. Verify the compiled node against a simulated gateway.
- [x] Search and workflow. Test a three-message conversation through Sent and 250 messages across pages. Extend mail.py and server.py to page by reference, report incomplete scope, batch threads, return compact search results, preview/apply/undo label sets and avoid repeated full attachment reads. Verify revoked access, retries, changed folder identities and new arrivals.
- [x] Agent workflows. Surface owners waiting for replies and messages requiring attention, extract only explicitly authorized writing examples, support style review and link drafts, files and deadlines. Verify in synthetic conversations. Keep alias selection restricted to connected senders and indicate local label colors.
- [x] Integration. Regenerate the n8n catalog, update the skill and README, run the full Python and n8n suites, validate manifests and package imports, and review the final diff. Commit only the audited paths.

## Verification on Windows

- Built and unpacked the Python 3.13 wheel in a temporary directory. Checked the import path, version and the correspondence of all 57 MCP tool names to the n8n catalog. All 169 tests passed using the local test dependencies.
- Checked a 250-message conversation spanning two folders, stable pages and restricted scope. A synthetic 100,000-message search returned 25 references with a single bounded UID SEARCH and zero FETCH calls. A 1 MiB attachment required one full read across 16 chunks, with matching SHA-256.
- Exercised 1,000-message previews, additions, resumed jobs and undo with IMAP keywords and local-only labels. Verified that later arrivals and existing labels were left alone, manual changes survived undo, and lost replies remained available for review.
- Ran 11 n8n tests and the isolated HTTPS gateway with simulated IMAP. Verified trigger redelivery, explicit acknowledgement and rejection of stale receipts.
- Checked the marketplace manifests and both plugin archives. Launched the standalone Windows x64 build with an empty profile and listed all 57 tools.

No production mailbox operations, live model quota consumption or stable release were part of these checks. The follow-up digest uses header evidence from a bounded time window. The agent checks message text before inferring commitments. IMAP alone cannot identify a removal and re-addition of the same flag by another client between observations.
