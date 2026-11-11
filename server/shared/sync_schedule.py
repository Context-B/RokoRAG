# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Schedule validation and wall-clock calculations shared by API and worker."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from croniter import croniter
from pydantic import BaseModel, Field, model_validator
from typing import Literal

UTC = timezone.utc
WARNING = ('Sync scans the whole watched folder, even when no files have changed. '
           'Running more often than every 10 minutes can create substantial filesystem and database load, '
           'especially for large folders. Scheduled runs are skipped while this folder already has an active indexing job.')


class SyncSchedule(BaseModel):
    enabled: bool = True
    kind: Literal['interval', 'daily', 'weekly', 'monthly', 'cron'] = 'daily'
    timezone: str = 'UTC'
    interval_minutes: int = Field(default=60, ge=1, le=525600)
    time: str = '02:00'
    weekdays: list[int] = Field(default_factory=lambda: [1])
    day: int = Field(default=1, ge=1, le=31)
    expression: str = Field(default='', max_length=200)

    @model_validator(mode='after')
    def validate_schedule(self):
        try:
            ZoneInfo(self.timezone)
        except (KeyError, ValueError) as exc:
            raise ValueError('Choose a valid IANA timezone, such as America/Los_Angeles.') from exc
        if len(self.time) != 5 or self.time[2] != ':' or not self.time.replace(':','').isdigit():
            raise ValueError('Enter a time in HH:MM format.')
        hour, minute = map(int, self.time.split(':'))
        if hour > 23 or minute > 59:
            raise ValueError('Enter a valid time.')
        if not self.weekdays or any(d < 0 or d > 6 for d in self.weekdays):
            raise ValueError('Select weekdays from Sunday (0) through Saturday (6).')
        expression = self.cron_expression
        if self.kind != 'interval':
            # Intentionally only standard five-field cron, without extensions or random schedules.
            import re
            if len(expression.split()) != 5 or not re.fullmatch(r'[0-9A-Za-z*/?,\- ]+', expression) or '?' in expression:
                raise ValueError('Use a standard five-field cron expression: minute hour day month weekday.')
            words=re.findall(r'[A-Za-z]+', expression.lower())
            if any(word not in ('jan','feb','mar','apr','may','jun','jul','aug','sep','oct','nov','dec','sun','mon','tue','wed','thu','fri','sat') for word in words):
                raise ValueError('Use standard cron fields without random or extended operators.')
            if not croniter.is_valid(expression, strict=True):
                raise ValueError('Invalid cron expression.')
            self.next_times(datetime.now(UTC), count=1)
        return self

    @property
    def cron_expression(self):
        hour, minute = map(int, self.time.split(':'))
        return {'daily': f'{minute} {hour} * * *',
                'weekly': f'{minute} {hour} * * {",".join(map(str,sorted(set(self.weekdays))))}',
                'monthly': f'{minute} {hour} {self.day} * *',
                'cron': self.expression.strip()}.get(self.kind, '')

    def next_times(self, after, *, anchor=None, count=5):
        if self.kind == 'interval':
            anchor = anchor or after
            period = timedelta(minutes=self.interval_minutes)
            first = anchor + max(1, (after-anchor)//period + 1)*period
            return [first + i*period for i in range(count)]
        zone = ZoneInfo(self.timezone)
        local = after.astimezone(zone).replace(tzinfo=None)
        iterator = croniter(self.cron_expression, local, max_years_between_matches=8)
        result=[]
        # Iterate naive local times, choosing fold=0. Round-trip rejects nonexistent times.
        for _ in range(count + 3000):
            try:
                wall = iterator.get_next(datetime)
            except (ValueError, StopIteration) as exc:
                raise ValueError('The schedule has no occurrence within the next eight years.') from exc
            candidate=wall.replace(tzinfo=zone, fold=0).astimezone(UTC)
            if candidate <= after or candidate.astimezone(zone).replace(tzinfo=None) != wall:
                continue
            result.append(candidate)
            if len(result) == count:
                return result
        raise ValueError('Unable to calculate the next scheduled time.')

    def preview(self, now=None):
        now=now or datetime.now(UTC)
        times=self.next_times(now)
        frequent=self.interval_minutes < 10 if self.kind == 'interval' else self._frequent(now)
        zone=ZoneInfo(self.timezone)
        return {'summary':self.summary(),
                'next_runs':[t.astimezone(zone).isoformat() for t in times],
                'warning': WARNING if frequent else ''}

    def summary(self):
        if self.kind == 'interval':
            hours=self.interval_minutes % 60 == 0
            value=self.interval_minutes // 60 if hours else self.interval_minutes
            unit='hour' if hours else 'minute'
            description=f'Every {value} {unit}{"s" if value != 1 else ""}'
        elif self.kind == 'daily':
            description=f'Daily at {self.time}'
        elif self.kind == 'weekly':
            days=['Sunday','Monday','Tuesday','Wednesday','Thursday','Friday','Saturday']
            description=f'{", ".join(days[d] for d in sorted(set(self.weekdays)))} at {self.time}'
        elif self.kind == 'monthly':
            description=f'Day {self.day} of each month at {self.time} (skip months without this day)'
        else:
            description=f'Cron: {self.cron_expression}'
        return f'{description} - {self.timezone}'

    def _frequent(self, now):
        expanded=croniter(self.cron_expression).expanded
        minutes=list(range(60)) if expanded[0] == ['*'] else expanded[0]
        hours=list(range(24)) if expanded[1] == ['*'] else expanded[1]
        ticks=sorted(h*60+m for h in hours for m in minutes)
        if any(b-a < 10 for a,b in zip(ticks,ticks[1:])):
            return True
        if 1440-ticks[-1]+ticks[0] >= 10:
            return False
        # Only adjacent eligible dates can have a short gap across midnight.
        iterator=croniter('0 0 '+ ' '.join(self.cron_expression.split()[2:]),
                          now.astimezone(ZoneInfo(self.timezone)).replace(tzinfo=None), max_years_between_matches=8)
        previous=None
        for _ in range(370):
            try:
                day=iterator.get_next(datetime)
            except (ValueError, StopIteration):
                break
            if previous and (day-previous).days == 1:
                return True
            previous=day
        return False
