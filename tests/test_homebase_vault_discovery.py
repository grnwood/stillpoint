import hashlib
import json

from fastapi.testclient import TestClient

from sp.server import api


def test_homebase_discovery_requires_server_password_even_on_loopback(tmp_path, monkeypatch):
    monkeypatch.setattr(api, 'SERVER_ADMIN_PASSWORD', 'test-server-password')
    monkeypatch.setattr(api, '_VAULTS_ROOT', str(tmp_path))
    root = tmp_path / 'homebase'
    root.mkdir()
    (root / '.gc').mkdir()
    vault = root / '11111111-2222-3333-4444-555555555555'
    vault.mkdir()
    # Match the storage layout used by the Homebase bootstrap endpoint.
    (vault / 'meta.json').write_text(json.dumps({'vault_name': 'Named vault'}), encoding='utf-8')
    with TestClient(api.app, client=('127.0.0.1', 12345)) as client:
        path = '/v1/homebase/bootstrap/vaults'
        assert client.get(path).status_code == 403
        assert client.get(path, headers={'X-Server-Admin-Password': 'wrong'}).status_code == 403
        password_hash = hashlib.sha256(b'test-server-password').hexdigest()
        response = client.get(path, headers={'X-Server-Admin-Password': password_hash})
        assert response.status_code == 200
        assert [item['vault_id'] for item in response.json()['vaults']] == [vault.name]
        assert response.json()['vaults'][0]['vault_name'] == 'Named vault'
