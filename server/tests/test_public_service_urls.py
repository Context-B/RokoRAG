import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from shared.public_urls import (URL_PATHS, child_url, from_environment, public_urls,
                                route_rule, settings_for)
from scripts.deployment import docker_operations as ops
from scripts.deployment import ingress_render
from tests.test_swarm_deploy import configuration


def profile(host='server.example.com', **extra):
    return dict(version=1, hostname=host, mode='generated', revision='a'*32, validity_days=365, **extra)


@pytest.mark.parametrize('host,origin', [
    ('SERVER.example.com','https://server.example.com'),
    ('192.168.13.8','https://192.168.13.8'),
    ('2001:db8::5','https://[2001:db8::5]'),
])
def test_managed_addresses(host, origin):
    """
    GIVEN public service URLs with the supplied host, origin cases.
    WHEN URL_PATHS.items() runs.
    THEN urls equals {key: origin + path for key, path in URL_PATHS.items()} and
      child_url() equals origin + '/identity/realms/rokorag'.
    """
    urls=public_urls(profile(host))
    assert urls=={key:origin+path for key,path in URL_PATHS.items()}
    assert child_url(urls['KEYCLOAK_PUBLIC_URL'],'realms/rokorag')==origin+'/identity/realms/rokorag'
    assert child_url(urls['SIGNOZ_PUBLIC_URL'],'api/v1/query')==origin+'/logs/api/v1/query'


def test_identity_and_tunnel_origins_remain_separate():
    """
    GIVEN the public service URLs case configured with before.
    WHEN settings_for() runs.
    THEN result['KEYCLOAK_PUBLIC_URL'] equals 'https://server.example.com/identity' and
      result['CONSOLE_PUBLIC_URL'] equals 'https://server.example.com'.
    """
    config={'ingress':profile(identity_origin='https://login.example.net'),
            'settings':{'CONSOLE_PUBLIC_URL':'https://stale.invalid','ROKORAG_CLAUDE_ORIGIN':'https://claude.example.net'}}
    before=deepcopy(config)
    result=settings_for(config)
    assert result['KEYCLOAK_PUBLIC_URL']=='https://server.example.com/identity'
    assert result['CONSOLE_PUBLIC_URL']=='https://server.example.com'
    assert result['SIGNOZ_PUBLIC_URL']=='https://server.example.com/logs/'
    assert result['ROKORAG_CLAUDE_ORIGIN']=='https://claude.example.net'
    assert config==before


def test_save_load_change_and_restore_without_duplicate_settings(tmp_path):
    """
    GIVEN the public service URLs case configured with path.
    WHEN ops.read_settings() runs.
    THEN loaded['settings']['SIGNOZ_PUBLIC_URL'] equals
      'https://server.example.com/logs/' and URL_PATHS.keys() &
      stored['settings'].keys() is false or empty.
    """
    config={key:value for key,value in configuration().items() if key in ops.EDITABLE_FIELDS}
    config['ingress']=profile()
    config['settings'].update({key:'https://stale.invalid' for key in URL_PATHS})
    path=tmp_path/'settings.json'
    # Existing installations may contain stale values.
    path.write_text(json.dumps(config))
    loaded=ops.read_settings(path)
    assert loaded['settings']['SIGNOZ_PUBLIC_URL']=='https://server.example.com/logs/'
    ops.write_json(path,loaded)
    stored=json.loads(path.read_text())
    assert not URL_PATHS.keys() & stored['settings'].keys()
    assert stored['ingress']==config['ingress']
    previous=deepcopy(stored)
    stored['ingress']['hostname']='new.example.com'
    ops.write_json(path,stored)
    assert ops.read_settings(path)['settings']['KEYCLOAK_PUBLIC_URL']=='https://new.example.com/identity'
    ops.write_json(path,previous)
    assert ops.read_settings(path)['settings']['KEYCLOAK_PUBLIC_URL']=='https://server.example.com/identity'


def test_development_explicit_urls_keep_their_origins_and_ports():
    """
    GIVEN the public service URLs fixtures used by this case.
    WHEN settings_for() runs.
    THEN result['SIGNOZ_PUBLIC_URL'] equals 'http://monitor.example.com:18040/custom/'
      and result['KEYCLOAK_PUBLIC_URL'] equals 'https://identity.example.com/custom'.
    """
    config={'settings':{'SIGNOZ_PUBLIC_URL':'http://monitor.example.com:18040/custom',
                        'KEYCLOAK_PUBLIC_URL':'https://identity.example.com/custom/'}}
    result=settings_for(config)
    assert result['SIGNOZ_PUBLIC_URL']=='http://monitor.example.com:18040/custom/'
    assert result['KEYCLOAK_PUBLIC_URL']=='https://identity.example.com/custom'
    assert from_environment('SIGNOZ_PUBLIC_URL',result)==result['SIGNOZ_PUBLIC_URL']


@pytest.mark.parametrize('value', ['https://user:password@example.com', 'https://host/path?x=1',
                                  'https://host/#fragment', 'https://host:invalid', '//host', 'https://host\\other'])
def test_invalid_public_base_urls_fail(value):
    """
    GIVEN public service URLs with the supplied value cases.
    WHEN pytest.raises() runs.
    THEN ValueError is raised.
    """
    with pytest.raises(ValueError):
        from_environment('CONSOLE_PUBLIC_URL',{'CONSOLE_PUBLIC_URL':value})


@pytest.mark.parametrize('path',['/api','../api','https://other/api','//other/api'])
def test_child_endpoints_cannot_replace_the_service_base(path):
    """
    GIVEN public service URLs with the supplied path cases.
    WHEN pytest.raises() runs.
    THEN child endpoints cannot replace the service base.
    """
    with pytest.raises(ValueError):
        child_url('https://server.example.com/logs/',path)


def test_rendered_consumers_use_one_address_map(tmp_path):
    """
    GIVEN the public service URLs fixtures used by this case.
    WHEN ops.render() runs.
    THEN stack['services']['console']['environment'][key] equals value and
      stack['services']['traefik']['environment'][key] equals expected[key].
    """
    config=configuration()
    config['ingress']=profile()
    config['observability']=True
    config['settings']['TRAEFIK_DASHBOARD_ENABLED']='true'
    with patch.object(ingress_render,'directory',return_value=tmp_path):
        stack=ops.render(config)[0]
    expected=public_urls(config['ingress'])
    for key,value in expected.items():
        assert stack['services']['console']['environment'][key]==value
    for key in ('CONSOLE_PUBLIC_URL','KEYCLOAK_PUBLIC_URL','SIGNOZ_PUBLIC_URL','TRAEFIK_DASHBOARD_PUBLIC_URL'):
        assert stack['services']['traefik']['environment'][key]==expected[key]
    assert stack['services']['signoz']['environment']['SIGNOZ_GLOBAL_EXTERNAL__URL']==expected['SIGNOZ_PUBLIC_URL']
    for service,router,key in [('console','console-ui','CONSOLE_PUBLIC_URL'),('keycloak','identity','KEYCLOAK_PUBLIC_URL'),
                               ('signoz','signoz-ui','SIGNOZ_PUBLIC_URL'),('traefik','traefik-dashboard','TRAEFIK_DASHBOARD_PUBLIC_URL')]:
        assert route_rule(key) in stack['services'][service]['deploy']['labels'][f'traefik.http.routers.{router}.rule']


def test_upgrade_refreshes_generated_routes_without_reissuing_certificates(tmp_path):
    """
    GIVEN the public service URLs case configured with manager.
    WHEN ingress_service.install() runs.
    THEN upgrade refreshes generated routes without reissuing certificates.
    """
    from scripts.deployment import ingress_service
    manager=SimpleNamespace(root=tmp_path,config={'ingress':profile(),'stack':'rokorag'},settings=tmp_path/'settings.json')
    with patch.object(ingress_service,'Manager',return_value=manager), \
         patch.object(ingress_service.sys,'platform','linux'), \
         patch.object(ingress_service.os,'geteuid',return_value=0,create=True), \
         patch.object(ingress_service,'unit_text',return_value='unit'), \
         patch.object(ingress_service,'install_unit'):
        ingress_service.install(manager.settings)
    generated=json.loads((tmp_path/'dynamic/tls.yml').read_text())
    assert 'logs-slash' in generated['http']['middlewares']
    assert generated['http']['middlewares']['identity-prefix']['stripPrefix']['prefixes']==['/identity']
    assert (tmp_path/'dynamic/navigation.yml').is_file()
    assert not (tmp_path/'certificates').exists()
