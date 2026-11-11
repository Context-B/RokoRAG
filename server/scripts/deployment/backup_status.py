"""Fail-closed backup readiness from machine observations, never attestations."""
from datetime import datetime, timezone


def age(value, now):
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            return float('inf')
        seconds = (now - stamp).total_seconds()
        return seconds if seconds >= -5 else float('inf')
    except (ValueError, TypeError):
        return float('inf')


def evaluate(document, now=None):
    now = now or datetime.now(timezone.utc)
    observation = document.get('observation', {})
    job = document.get('job', {})
    reasons, warnings = [], []
    state = 'Not configured'
    if job.get('state') == 'running' and job.get('action') == 'recover':
        state = 'Recovery in progress'
    elif document.get('database_id'):
        state = 'Verification pending'
        if job.get('state') == 'failed':
            reasons.append('The most recent backup operation failed. Review its progress and retry.')
        if not observation.get('backup'):
            state = 'Initial backup running' if job.get('state') == 'running' else 'Verification pending'
        if age(observation.get('checked_at'), now) > 120:
            reasons.append('Backup monitoring is stale or unavailable.')
        if observation.get('error'):
            reasons.append(observation['error'])
        if observation.get('drift'):
            reasons.append('Databasus configuration differs from the managed policy.')
        wal = observation.get('wal', {})
        lag = age(wal.get('latestRestorableAt'), now)
        if lag > 300:
            reasons.append('The latest recoverable point is more than five minutes old or unknown.')
        elif lag > 180:
            warnings.append('The recovery point is approaching the five-minute data-loss target.')
        if wal.get('health', {}).get('level') != 'HEALTHY':
            reasons.append('Continuous WAL protection is not healthy.')
        current = wal.get('current') or {}
        if current.get('slotWalStatus') in {'lost', 'unreserved'}:
            reasons.append('The replication slot is at risk or has lost required WAL.')
        if observation.get('disk_free_bytes', 0) < 5 * 1024 ** 3:
            reasons.append('Backup host free disk space is below 5 GiB.')
        if age((observation.get('backup') or {}).get('completedAt'), now) > 26 * 3600:
            reasons.append('No successful full backup in the last 26 hours.')
        verification = document.get('verification', {})
        package = document.get('package', {})
        checks = {
            'storage': document.get('storage_verified') is True,
            'notifications': document.get('notifier_verified') is True,
            'recovery_key': document.get('key_verified') is True,
            'recovery_package': package.get('verified') is True and age(package.get('created_at'), now) <= 26 * 3600,
            'independent_recovery': document.get('recovery_bootstrap_verified') is True,
            'restore': verification.get('passed') is True and age(verification.get('finished_at'), now) <= 7 * 86400,
            'configuration': verification.get('fingerprint') == document.get('fingerprint') and bool(document.get('fingerprint')),
        }
        if all(checks.values()) and not reasons:
            state = 'Protected'
        elif reasons:
            state = 'Degraded'
        for name, passed in checks.items():
            if not passed:
                reasons.append(name.replace('_', ' ').capitalize() + ' verification is pending.')
    else:
        reasons.append('Complete backup setup in this page.')
    return dict(state=state, protected=state == 'Protected', reasons=reasons,
                warnings=warnings, job=job, checked_at=observation.get('checked_at'),
                latest_restorable_at=observation.get('wal', {}).get('latestRestorableAt'),
                backup={key: value for key, value in (observation.get('backup') or {}).items()
                        if key in {'id', 'status', 'type', 'completedAt', 'createdAt', 'sizeMb'}},
                verification=document.get('verification', {}))
