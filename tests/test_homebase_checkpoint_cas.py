import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

from fastapi import FastAPI
from fastapi.testclient import TestClient

from sp.server.homebase_api import register_homebase_routes


def test_homebase_conditional_publication_preserves_the_winning_head(tmp_path):
    app = FastAPI()
    register_homebase_routes(app, ensure_vaults_root=lambda: tmp_path, admin_dependency=lambda: {})
    with TestClient(app) as client:
        created = client.post('/v1/homebase/bootstrap/create', json={'username': 'owner', 'password': 'test-owner'}).json()
        vault = created['vault_id']
        base = f'/v1/homebase/{vault}'
        auth = {'Authorization': f"Bearer {created['access_token']}"}
        binary = {**auth, 'Content-Type': 'application/octet-stream'}
        assert client.get(base + '/auth/me', headers=auth).json()['checkpoint_cas'] is True

        def stage(content):
            object_id = hashlib.sha256(content).hexdigest()
            assert client.put(base + '/objects/' + object_id, content=content, headers=binary).status_code == 200
            manifest = json.dumps({'schema_version': 1, 'vault_id': vault, 'entries': {'Page/Page.md': {'kind': 'file', 'size': len(content), 'mtime': 1, 'object_id': object_id}}}).encode()
            checkpoint = hashlib.sha256(manifest).hexdigest()
            assert client.put(base + '/manifests/' + checkpoint, headers=binary, content=manifest).status_code == 200
            return checkpoint

        first, second, third = [stage(value) for value in (b'first', b'second', b'third')]
        endpoint = base + '/latest/cas'
        def publish(checkpoint, expected):
            return client.put(endpoint, headers=auth, json={'checkpoint_id': checkpoint, 'expected_checkpoint_id': expected})
        assert publish(first, None).status_code == 200
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda checkpoint: publish(checkpoint, first), (second, third)))
        assert sorted(response.status_code for response in results) == [200, 409]
        winner = client.get(base + '/latest', headers=auth).json()['checkpoint_id']
        assert winner in (second, third)
        assert publish(winner, first).status_code == 200
        assert publish(first, None).status_code == 409
        assert client.put(base + '/latest', headers=auth, json={'checkpoint_id': first}).status_code == 409
        assert client.get(base + '/latest', headers=auth).json()['checkpoint_id'] == winner
        assert publish('a' * 64, winner).status_code == 409
        assert client.post(base + '/users', headers=auth, json={'username': 'reader', 'password': 'test-reader', 'role': 'normal', 'perm': 'read'}).status_code == 200
        reader = client.post('/v1/homebase/bootstrap/connect', json={'vault_id': vault, 'username': 'reader', 'password': 'test-reader'}).json()
        denied = client.put(endpoint, headers={'Authorization': f"Bearer {reader['access_token']}"}, json={'checkpoint_id': first, 'expected_checkpoint_id': winner})
        assert denied.status_code == 403
