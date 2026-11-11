"""Protocol 3 installation: enroll before application images or database work."""
from .requests import DeploymentRequest

class InstallWorkflow:
    def __init__(self, request, operations, ui=None):
        self.request, self.ops = request, operations

    def run(self):
        import sys
        if self.request.role == 'native':
            print('Start the installed Native service, then run scripts/create-pairing-code.ps1 as Administrator. Paste the code into Linux setup.')
            return 0
        if not sys.platform.startswith('linux') or self.request.layout == 'one-machine':
            raise ValueError('Protocol 3 supports Windows Native with a separate Linux Docker host. WSL and macOS evaluation are deferred.')
        return self.ops.swarm.execute(DeploymentRequest(
            operation='plan' if self.request.plan else 'setup', config=self.request.config,
            timeout=self.request.timeout, yes=self.request.yes, native_integration='enable',
            chat_auth=self.request.chat_auth, chat_identity=self.request.chat_identity,
            native_endpoint=self.request.native_endpoint))
