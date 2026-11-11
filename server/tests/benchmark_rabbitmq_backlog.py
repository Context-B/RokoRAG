# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Isolated broker test. Use only a disposable RABBITMQ_URL; purges its file queues."""
import asyncio
import json
import os
import time
from pathlib import Path
from shared.rabbitmq import Publisher, queue_count


async def main():
    if not os.environ.get('RABBITMQ_URL') or os.environ.get('RABBITMQ_BENCHMARK_DISPOSABLE') != '1':
        raise RuntimeError('Set an isolated RABBITMQ_URL and RABBITMQ_BENCHMARK_DISPOSABLE=1; this test purges file queues')
    count = int(os.environ.get('BACKLOG_COUNT', '1000000'))
    async with Publisher() as publisher:
        for i in range(queue_count()):
            await (await publisher.channel.get_queue(f'rokorag.files.{i}')).purge()
        started = time.monotonic()
        for base in range(0, count, 512):
            await asyncio.gather(*[publisher.file({'message_id': str(i),
                'file_path': f'/benchmark/{i}.txt', 'operation': 'update'})
                for i in range(base, min(base + 512, count))])
            if base % (512 * 100) == 0:
                print(f'Confirmed {base} / {count}', flush=True)
        elapsed = time.monotonic() - started
        result = {'confirmed': count, 'seconds': elapsed, 'files_per_second': count / elapsed,
                  'outstanding_limit': 512, 'queues': queue_count()}
        print(json.dumps(result), flush=True)
        Path('.local/rabbitmq-backlog.json').write_text(json.dumps(result, indent=2))


if __name__ == '__main__':
    asyncio.run(main())
