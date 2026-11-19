# SPDX-License-Identifier: GPL-3.0-only
# Copyright (c) 2026 Context B LLC
import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from deployment.swarm import docker_target as target
from scripts.deployment import docker_operations as swarm


class DockerTargetTests(unittest.TestCase):
    def test_wsl_cold_start_retries_same_target_once(self):
        """
        GIVEN the docker target fixtures used by this case.
        WHEN docker.run() runs.
        THEN WSL cold start retries same target once.
        """
        with patch.object(swarm.sys, 'platform', 'win32'), patch.object(swarm.subprocess, 'run') as run:
            run.side_effect = [subprocess.TimeoutExpired('wsl', 15), Mock(returncode=0, stdout='{"ID":"same-engine"}')]
            docker = swarm.Docker({'docker_context': 'default', 'wsl_distribution': 'Ubuntu-24.04'})
            self.assertEqual(json.loads(docker.run('info', '--format', '{{json .}}'))['ID'], 'same-engine')
            self.assertEqual([c.kwargs['timeout'] for c in run.call_args_list], [15, 45])
            self.assertEqual(run.call_args_list[0].args, run.call_args_list[1].args)

    def test_wsl_startup_retry_is_bounded(self):
        """
        GIVEN the docker target fixtures used by this case.
        WHEN docker.run() runs.
        THEN WSL startup retry is bounded.
        """
        with patch.object(swarm.sys, 'platform', 'win32'), patch.object(swarm.subprocess, 'run', side_effect=subprocess.TimeoutExpired('wsl', 15)) as run:
            docker = swarm.Docker({'docker_context': 'default', 'wsl_distribution': 'Ubuntu-24.04'})
            with self.assertRaisesRegex(swarm.DeploymentError, 'startup retry'):
                docker.run('info')
            self.assertEqual(run.call_count, 3)  # Two probes, then bounded WSL inventory.

    def test_wsl_failure_diagnostics_distinguish_stopped_running_missing_and_unknown(self):
        """
        GIVEN the docker target fixtures used by this case.
        WHEN target.wsl_connection_diagnostic() runs.
        THEN expected appears in message and all() is true.
        """
        for registered, running, expected in [
            ('Ubuntu-24.04', '', 'is stopped'),
            ('Ubuntu-24.04', 'Ubuntu-24.04', 'is running'),
            ('Other', '', 'not registered'),
        ]:
            with self.subTest(expected=expected), patch.object(target.subprocess, 'run') as run:
                run.side_effect = [Mock(returncode=0, stdout=value.encode('utf-16-le')) for value in (registered, running)]
                message = target.wsl_connection_diagnostic('Ubuntu-24.04')
                self.assertIn(expected, message)
                self.assertTrue(all(call.args[0][:2] == ['wsl.exe', '--list'] for call in run.call_args_list))
        with patch.object(target.subprocess, 'run', side_effect=subprocess.TimeoutExpired('wsl', 5)):
            self.assertIn('Could not determine', target.wsl_connection_diagnostic('Ubuntu-24.04'))

    def test_wsl_bind_paths_use_selected_distribution(self):
        """
        GIVEN the docker target fixtures used by this case.
        WHEN swarm.linux_bind() runs.
        THEN swarm.linux_bind() equals '/mnt/c/test/data' and run.call_args.args[0]
          equals the expected value.
        """
        with patch.object(swarm.subprocess, 'run', return_value=Mock(returncode=0, stdout='/mnt/c/test/data\n')) as run:
            self.assertEqual(swarm.linux_bind('C:\\test\\data', 'Ubuntu-24.04'), '/mnt/c/test/data')
            self.assertEqual(run.call_args.args[0], ['wsl.exe', '-d', 'Ubuntu-24.04', '--exec', 'wslpath', '-a', '-u', 'C:/test/data'])
        with patch.object(swarm.subprocess, 'run', return_value=Mock(returncode=1, stdout='')):
            with self.assertRaises(swarm.DeploymentError):
                swarm.linux_bind('C:/test/data', 'Ubuntu-24.04')

    def test_only_interactive_windows_offers_reselection(self):
        """
        GIVEN the docker target fixtures used by this case.
        WHEN target.ensure_connection() runs.
        THEN configure.called equals expected and selected['docker_context'] equals
          'new' if expected else 'unavailable'.
        """
        config = {'docker_context':'unavailable'}
        for platform, interactive, expected in [('win32',True,True),('win32',False,False),('linux',True,False),('darwin',True,False)]:
            with self.subTest(platform=platform,interactive=interactive), patch.object(target.sys,'platform',platform), \
                    patch.object(target.sys.stdin,'isatty',return_value=interactive), patch.object(swarm,'Docker') as docker, \
                    patch.object(target,'configure',return_value={'docker_context':'new'}) as configure, \
                    contextlib.redirect_stdout(io.StringIO()):
                docker.return_value.run.side_effect=swarm.DeploymentError('connection failed')
                selected = target.ensure_connection(Path('deployment.json'),config)
                self.assertEqual(configure.called,expected)
                self.assertEqual(selected['docker_context'],'new' if expected else 'unavailable')

    def test_deploy_dispatches_engine(self):
        """
        GIVEN the docker target fixtures used by this case.
        WHEN deploy.main() runs.
        THEN deploy.main() equals 0 and main receives the expected call.
        """
        from scripts import deploy
        with patch.object(deploy.sys,'argv',['deploy.py','engine']),patch.object(deploy,'deployment_command',return_value=0) as main:
            self.assertEqual(deploy.main(),0)
        main.assert_called_once_with(['engine'])

    def test_non_windows_never_invokes_wsl(self):
        """
        GIVEN the docker target fixtures used by this case.
        WHEN target.discover_wsl() runs.
        THEN target.discover_wsl() equals [] and run receives no calls.
        """
        for platform in ('linux', 'darwin'):
            with self.subTest(platform=platform), patch.object(target.sys, 'platform', platform), patch.object(target.subprocess, 'run') as run:
                self.assertEqual(target.discover_wsl(), [])
                with self.assertRaisesRegex(swarm.DeploymentError, 'Windows host'):
                    swarm.Docker({'docker_context':'default','wsl_distribution':'Ubuntu'})
                run.assert_not_called()

    def test_discovery_uses_running_distributions_and_local_socket(self):
        """
        GIVEN the docker target case configured with info.
        WHEN 'Ubuntu/r/ndocker-desktop/r/n'.encode() runs.
        THEN discovery uses running distributions and local socket.
        """
        info = {'ID':'engine','OSType':'linux','Swarm':{'ControlAvailable':True}}
        def run(command, **kwargs):
            if '--list' in command:
                return Mock(returncode=0,stdout='Ubuntu\r\ndocker-desktop\r\n'.encode('utf-16-le'))
            self.assertIn('Ubuntu',command)
            self.assertIn('unix:///var/run/docker.sock',command)
            return Mock(returncode=0,stdout=json.dumps(info) if 'info' in command else 'rokorag (14 services)\n')
        with patch.object(target.sys,'platform','win32'), patch.object(target.subprocess,'run',side_effect=run):
            found = target.discover_wsl()
        self.assertEqual(len(found),1)
        self.assertIn('rokorag (14 services)',found[0][1])

    def test_wsl_build_translates_paths_and_preserves_stdin(self):
        """
        GIVEN the docker target fixtures used by this case.
        WHEN docker.run() runs.
        THEN WSL build translates paths and preserves stdin.
        """
        with patch.object(swarm.sys,'platform','win32'), patch.object(swarm.subprocess,'run',side_effect=[
                Mock(returncode=0,stdout='/mnt/c/project folder\n'),Mock(returncode=0,stdout='ok')]) as run:
            docker = swarm.Docker({'docker_context':'old-ssh','wsl_distribution':'Ubuntu'})
            self.assertEqual(docker.run('build',r'C:\project folder',input='payload'),'ok')
        self.assertEqual(run.call_args.args[0][-1],'/mnt/c/project folder')
        self.assertEqual(run.call_args.kwargs['input'],'payload')
        self.assertNotIn('old-ssh',run.call_args.args[0])

    def test_zero_exit_info_failure_and_timeout_are_connection_errors(self):
        """
        GIVEN the docker target fixtures used by this case.
        WHEN swarm.Docker('test').run() runs.
        THEN zero exit info failure and timeout are connection errors.
        """
        with patch.object(swarm.subprocess,'run',return_value=Mock(returncode=0,stdout=json.dumps({'ServerErrors':['private error'],'OSType':''}))):
            with self.assertRaisesRegex(swarm.DeploymentError,'Cannot reach'):
                swarm.Docker('test').run('info','--format','{{json .}}')
        with patch.object(swarm.subprocess,'run',side_effect=subprocess.TimeoutExpired('docker',15)):
            with self.assertRaisesRegex(swarm.DeploymentError,'timed out'):
                swarm.Docker('test').run('info')

    def test_selection_persists_and_reload_reuses_distribution(self):
        """
        GIVEN the docker target fixtures used by this case.
        WHEN swarm.load_configuration() runs.
        THEN swarm.load_configuration(path)['wsl_distribution'] equals 'Ubuntu' and
          'wsl_distribution' is absent from json.loads().
        """
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'deployment.json'
            config = swarm.read_settings(swarm.DEFAULT_CONFIG, identity_mode='native_single_user')
            swarm.write_json(path,{k:config[k] for k in swarm.EDITABLE_FIELDS})
            saved = Path(directory)/'state.json'
            swarm.save_state(saved,dict(config,volumes={'test_data':'created'}))
            for valid in (False,True):
                with patch.object(target,'select_target',return_value={'docker_context':'default','wsl_distribution':'Ubuntu'}), \
                        patch.object(swarm,'state_path',return_value=saved),patch.object(swarm,'Docker') as docker, \
                        contextlib.redirect_stdout(io.StringIO()):
                    docker.return_value.run.return_value=json.dumps({'ID':'engine','OSType':'linux'})
                    docker.return_value.inspect.return_value={'CreatedAt':'created'} if valid else None
                    if valid:
                        target.configure(path)
                        self.assertEqual(swarm.load_configuration(path)['wsl_distribution'],'Ubuntu')
                    else:
                        with self.assertRaisesRegex(swarm.DeploymentError,'saved volume'):
                            target.configure(path)
                        self.assertNotIn('wsl_distribution',json.loads(path.read_text()))


if __name__ == '__main__':
    unittest.main()
