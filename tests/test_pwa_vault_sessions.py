from fastapi.testclient import TestClient

from sp.app import config
from sp.server import api
from sp.server.state import StateManager


def test_pwa_vault_sessions_isolate_auth_and_files(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'GLOBAL_CONFIG', tmp_path / 'preferences.json')
    monkeypatch.setattr(api, 'AUTH_ENABLED', True)
    monkeypatch.setattr(api, 'SERVER_ADMIN_PASSWORD', 'test-admin')
    monkeypatch.setattr(api, '_VAULTS_ROOT', str(tmp_path))
    monkeypatch.setattr(api, '_start_reindex_job', lambda *args, **kwargs: 'test-index')
    monkeypatch.setattr(api, 'vault_state', StateManager())

    first, second = tmp_path / 'first', tmp_path / 'second'
    for vault in (first, second):
        api._init_vault_db(vault)
        (vault / 'note.md').write_text(vault.name, encoding='utf-8')
    api.vault_state.set_root(str(first))

    with TestClient(api.app) as client:
        first_headers = {'X-Stillpoint-Window-Id': 'pwa-first'}
        second_headers = {'X-Stillpoint-Window-Id': 'pwa-second'}
        for vault, headers in ((first, first_headers), (second, second_headers)):
            selected = client.post('/api/vault/select', headers=headers, json={'path': str(vault)})
            assert selected.status_code == 200, selected.text
            setup = client.post('/auth/setup', headers=headers, json={'username': 'alice', 'password': 'test-password'})
            assert setup.status_code == 200, setup.text

        first_login = client.post('/auth/login', headers=first_headers, json={'username': 'alice', 'password': 'test-password'})
        second_login = client.post('/auth/login', headers=second_headers, json={'username': 'alice', 'password': 'test-password'})
        assert first_login.status_code == second_login.status_code == 200
        first_tokens = first_login.json()
        second_tokens = second_login.json()
        for headers, tokens in ((first_headers, first_tokens), (second_headers, second_tokens)):
            auth = {**headers, 'Authorization': f"Bearer {tokens['access_token']}"}
            assert client.get('/auth/me', headers=auth).status_code == 200

        wrong_auth = {**second_headers, 'Authorization': f"Bearer {first_tokens['access_token']}"}
        assert client.get('/auth/me', headers=wrong_auth).status_code == 401
        wrong_refresh = {**second_headers, 'Authorization': f"Bearer {first_tokens['refresh_token']}"}
        assert client.post('/auth/refresh', headers=wrong_refresh).status_code == 401
        valid_refresh = {**first_headers, 'Authorization': f"Bearer {first_tokens['refresh_token']}"}
        assert client.post('/auth/refresh', headers=valid_refresh).status_code == 200

        for name, expected in (('pwa-first', 'first'), ('pwa-second', 'second')):
            raw = client.get('/api/file/raw', params={'path': '/note.md', 'window_id': name})
            assert raw.status_code == 200
            assert raw.text == expected

        expired = {'X-Stillpoint-Window-Id': 'pwa-expired'}
        assert client.get('/auth/status', headers=expired).status_code == 410
        assert client.get('/api/file/raw', params={'path': '/note.md', 'window_id': 'pwa-expired'}).status_code == 410
        rebind = client.post('/api/vault/select', headers=first_headers, json={'path': str(second)})
        assert rebind.status_code == 400
        assert api.vault_state.get_root() == first
