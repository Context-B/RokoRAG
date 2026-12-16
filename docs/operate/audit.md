<!-- doc: id=operate.audit; audience=administrator; applies_to=Windows Native host; reviewed=2026-11-26 -->
# Security audit

RokoRAG records security events in the Windows Event Log on the Native host, in
**Event Viewer > Applications and Services Logs > RokoRAG > Audit** (channel
`RokoRAG/Audit`). There is no other audit store. Windows administrators own its
retention, archiving, access and forwarding to a SIEM.

Events cover pairing and certificates, AI provider and encryption keys, Console
sign-in and sign-out, access denials, sign-in history from Keycloak, protected
configuration changes, indexing, documents opened from citations, and backups and
restores. Passwords, keys, pairing codes, document content and request bodies
are never recorded. For event IDs and fields, see
[Audit event reference](../reference/audit-events.md).

**Audit recording is required.** If Native cannot record an event, it refuses
sensitive operations such as pairing, certificate renewal and reading stored
keys. Keep the log healthy.

**Routine indexing can continue during a Windows recording failure.** If Native
cannot confirm an event for a job, look for `Windows audit recording unconfirmed`
in the application or worker log. Use the event ID to check whether Windows
retained that event and the operation ID to find related records. Check job
status in **Indexing** before retrying. A warning alone does not mean the job
failed. The next confirmed submission in that process logs recovery.

The service log contains a limited diagnostic summary. It cannot replace the
Windows audit record. Follow the recording checks below even if indexing works.

## Which task do I need?

<!-- assistant: ask what the user sees. AUDIT_OUTCOME_UNCONFIRMED means the change may have happened: tell the user to check the result before retrying. Never suggest clearing the audit log; retention is the Windows administrator's decision. -->

| What happened | Task |
| --- | --- |
| You want to read recent events | [View audit events](#view-audit-events) |
| An operation failed with `AUDIT_UNAVAILABLE`, or setup said audit readiness needs attention | [Check and repair audit recording](#check-and-repair-audit-recording) |
| An operation reported `AUDIT_OUTCOME_UNCONFIRMED` | [If an outcome is unconfirmed](#if-an-outcome-is-unconfirmed) |
| The Console warns that sign-in history forwarding is unavailable or behind | [Sign-in history forwarding](#sign-in-history-forwarding) |
| You are deciding retention and collection | [Retention and collection](#retention-and-collection) |

## View audit events

1. **Windows Native host:** open **Event Viewer**.
2. Go to **Applications and Services Logs > RokoRAG > Audit**.
3. Select an event.
   - You should see: on **General**, a sentence describing what happened and who
     asked for it; on **Details**, the same event as JSON.

**Checkpoint:** recent events are listed, for example the pairing or Console
sign-in you expect.

To list them in PowerShell:

```powershell
Get-WinEvent -LogName 'RokoRAG/Audit' -MaxEvents 20 | Format-List TimeCreated,Id,Message
```

A request event does not mean the operation completed; look for its outcome
event with the same operation ID. If descriptions look out of date after an
upgrade, close and reopen Event Viewer.

## Check and repair audit recording

**Before you start, check:** Native is running and you can open PowerShell with
**Run as administrator** on the Windows Native host.

### Stage 1: Check

1. Run:

   ```powershell
   & 'C:\Program Files\RokoRAG\Native\RokoRAG.Agent.Host.exe' --audit-status
   ```

   - You should see: JSON with `"available": true` and
     `"sensitive_operations_blocked": false`.
   - If `available` is `false`: `last_error` gives the reason. Go to Stage 2.

This check writes a test event as the Native service account. A successful write
as an administrator does not prove the service account can record.

**Checkpoint:** you know whether recording works.

### Stage 2: Repair

2. Run:

   ```powershell
   Get-WinEvent -ListLog 'RokoRAG/Audit' | Format-List IsEnabled,MaximumSizeInBytes,LogMode,SecurityDescriptor
   ```

3. Check each of these and correct what is wrong:
   - `IsEnabled` is `True`.
   - The log is not full. If `LogMode` is `Retain` and the log has reached
     `MaximumSizeInBytes`, sensitive operations stop. Archive or export events,
     or change capacity or mode, following your organisation's policy.
   - The Native service account can read and write the channel. If someone
     changed the service account, review the channel permissions: setup does
     not overwrite them.
   - The **Windows Event Log** service is running and the disk has space.
4. Run `--audit-status` again, as in Stage 1.

**Checkpoint:** `"available": true`. Retry the operation that failed, after
checking whether part of it already happened.

If setup stopped because of audit readiness, run setup again now. Native stays
installed meanwhile; setup does not report it ready until recording works.

## If an outcome is unconfirmed

`AUDIT_OUTCOME_UNCONFIRMED` means the change was made, or may have been, but its
outcome event could not be confirmed. Nothing is rolled back, and secret values
are withheld.

1. Check the current state, for example the pairing status or the setting you
   changed.
2. Repair recording as in
   [Check and repair audit recording](#check-and-repair-audit-recording).
3. Retry only if the change did not happen.

Disconnecting a pairing and resetting Native's identity still work during an
audit outage; they report a warning instead.

## Sign-in history forwarding

Keycloak keeps sign-in and administrator events for 90 days. When Native is
enabled, RokoRAG copies them into the Windows audit log. Sign-in keeps working if
forwarding stops; it catches up from Keycloak's history when it recovers.

1. **Console:** on the **Dashboard**, open **Native Agent diagnostics**.
2. Find **Keycloak security audit forwarding**.
   - You should see: **Pending events**, **Oldest pending event** and **Last
     confirmed delivery**, with no warning.
   - If you see "Forwarding is unavailable or has not recently checked in": check
     that Native is running and the audit log is healthy (see
     [Check and repair audit recording](#check-and-repair-audit-recording)).
   - If you see "Pending events are approaching their 90-day expiry": restore
     forwarding now. Events older than 90 days are deleted from Keycloak and
     cannot be recovered.
   - If you see "Forwarding was interrupted beyond the 90-day retention period":
     some events may be missing from Windows. Record this for your auditors.

**Checkpoint:** **Last confirmed delivery** is recent and **Pending events** is
small.

The same event can occasionally appear twice, for example after an interruption
or a database restore. Duplicates share the same event UUID.

## Retention and collection

Setup registers the log with **256 MiB, overwrite oldest events, automatic
archives off**, gives the Native service account read and write access without
permission to clear it, and lets **Event Log Readers** read it. Setup never
changes these settings again, and Native never changes them.

| Mode | Effect |
| --- | --- |
| Overwrite oldest (`LogMode` `Circular`, the default) | Recording continues; the oldest events are lost when the log is full. Collect events before then. |
| Retain without overwrite (`LogMode` `Retain`) | Nothing is lost locally, but a full log stops sensitive operations. Monitor capacity. |

Confirmation proves an event reached the local log, not that your collector
received it. A Windows administrator can still clear the log. Use Windows Event
Forwarding or your SIEM to keep a copy elsewhere, and monitor its health.
Microsoft's [wevtutil documentation](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/wevtutil)
describes the controls.

Uninstalling Native does not remove or clear the audit log. To read old events
after uninstalling, export them and keep the message files in the
`AuditResources` folder beside the Native installation.
