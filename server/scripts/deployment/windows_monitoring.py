"""Adapt the shared SigNoz stack to the Windows container session.

configure_monitoring modifies a rendered stack and its config assets in memory.
It reads the packaged ClickHouse initializer and publishes no host endpoints.
"""
import yaml

from scripts.deployment.docker_operations import digest


def configure_monitoring(stack, assets, release, owner):
    """Prepare private collector inputs and retryable initialization for one WSLC deployment."""
    services = stack['services']
    collector = services['otel-collector']
    collector.pop('ports', None)
    for service in services.values():
        if service.pop('logging', None):
            # WSLC uses Docker JSON logs. The host exposes only the owned application log files.
            service.setdefault('labels', {})['rokorag.telemetry'] = 'true'
    for volume, target in [('monitoring_logs', '/var/log/rokorag'), ('monitoring_offsets', '/var/lib/otel-offsets')]:
        stack['volumes'][volume] = {'name': f'{owner}-{volume}'}
        collector.setdefault('volumes', []).append(dict(type='volume', source=volume, target=target, read_only=volume == 'monitoring_logs'))

    def asset(service, target, content):
        """Attach immutable config bytes by content hash so changed assets recreate the container."""
        key = 'config_' + digest(content)[:20]
        assets[key] = content
        stack['configs'][key] = {'external': True, 'name': owner + '_' + key}
        service.setdefault('configs', []).append({'source': key, 'target': target})

    mount = next(item for item in collector['configs'] if item['target'] == '/etc/otel-collector-config.yaml')
    config = yaml.safe_load(assets[mount['source']])
    collector['configs'].remove(mount)
    config['extensions']['file_storage'] = {'directory': '/var/lib/otel-offsets'}
    config['service']['extensions'].append('file_storage')
    config['receivers']['filelog/wsl'] = {
        'include': ['/var/log/rokorag/*.log'], 'start_at': 'beginning', 'storage': 'file_storage',
        'include_file_name': True, 'operators': [
            {'type': 'json_parser', 'timestamp': {'parse_from': 'attributes.time', 'layout_type': 'gotime',
                                                  'layout': '2006-01-02T15:04:05.999999999Z07:00'}},
            {'type': 'regex_parser', 'parse_from': 'attributes["log.file.name"]', 'regex': r'^(?P<service>.+)\.log$'},
            {'type': 'move', 'from': 'attributes.service', 'to': 'resource["service.name"]'},
            {'type': 'move', 'from': 'attributes.stream', 'to': 'attributes.source'},
            {'type': 'move', 'from': 'attributes.log', 'to': 'body'}]}
    config['service']['pipelines']['logs']['receivers'] = ['otlp', 'filelog/wsl']
    del config['receivers']['fluentforward']
    for field in config['processors']['resource/rokorag']['attributes']:
        if field['key'] == 'host.name':
            field['value'] = owner
        if field['key'] == 'deployment.environment':
            field['value'] = 'windows'
    asset(collector, mount['target'], yaml.safe_dump(config).encode())
    job = services['one-time-clickhouse-user-scripts']
    asset(job, '/run/configs/histogram-quantile.tar.gz', (release / 'deployment/signoz/histogram-quantile.tar.gz').read_bytes())
    job['entrypoint'] = ['/bin/sh']
    job['command'] = ['-ec', 'cd /var/lib/clickhouse/user_scripts; tar -xOzf /run/configs/histogram-quantile.tar.gz '
                      'histogram-quantile > histogramQuantile.tmp; chmod 755 histogramQuantile.tmp; '
                      'mv -f histogramQuantile.tmp histogramQuantile']
