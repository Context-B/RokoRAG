# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

from shared.rabbitmq import TaskPublisher


class TaskService:
    def start_bulk_index(self, job):
        publisher = TaskPublisher()
        try:
            return publisher.start_bulk_index(job.job_id, job.run_number)
        finally:
            publisher.close()
