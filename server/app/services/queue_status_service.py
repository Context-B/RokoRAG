# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC

"""Broker backlog metrics; source-file sizes and job counters stay in PostgreSQL."""
import base64
import json
import os
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen
from shared.rabbitmq import broker_url


def queue_status():
    broker = urlsplit(broker_url())
    credentials = f'{unquote(broker.username or "guest")}:{unquote(broker.password or "guest")}'
    url = os.environ.get('RABBITMQ_MANAGEMENT_URL', 'http://rabbitmq:15672')
    request = Request(url.rstrip('/') + '/api/queues/%2F', headers={
        'Authorization': 'Basic ' + base64.b64encode(credentials.encode()).decode()})
    with urlopen(request, timeout=5) as response:
        queues = json.load(response)
    return {'items': [{k: queue.get(k, 0) for k in (
        'name', 'messages_ready', 'messages_unacknowledged', 'message_bytes', 'consumers')}
        | {'ack_rate': queue.get('message_stats', {}).get('ack_details', {}).get('rate', 0)}
        for queue in queues if queue['name'].startswith('rokorag.')]}
