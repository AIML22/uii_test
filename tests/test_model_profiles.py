import asyncio
import sqlite3
import pytest
from fastapi.testclient import TestClient
from app.config import Settings
from app.main import create_app
from app.session_llm import PROFILE_DEFAULTS, format_lifetime
from tests.support import seed_admin


def settings_for(tmp_path):
    settings = Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/profiles.db', admin_login='operator', admin_password='operator-password')
    seed_admin(settings)
    return settings


def login(client, name='operator', password='operator-password'):
    client.cookies.clear()
    assert client.post('/api/auth/login', json={'login': name, 'password': password}).status_code == 200
    client.get('/')


@pytest.mark.parametrize('seconds, expected', [(0, '0 / 00 : 00 : 00'), (3661, '0 / 01 : 01 : 01'), (90061, '1 / 01 : 01 : 01'), (-1, '0 / 00 : 00 : 00')])
def test_lifetime_format(seconds, expected):
    assert format_lifetime(seconds) == expected


def test_three_profile_keys_only_in_ram_permissions_and_restart(tmp_path):
    settings = settings_for(tmp_path)
    app = create_app(settings)
    sentinels = ['SECRET_LLM_RAM_ONLY_123', 'SECRET_EMBED_RAM_ONLY_123', 'SECRET_VOICE_RAM_ONLY_123']
    with TestClient(app) as client:
        assert client.get('/api/model-config/embedding').status_code == 401
        user = client.post('/api/auth/register', json={'login': 'profile-auditor', 'password': 'personal-password'}).json()['user']
        assert client.post('/api/model-config/embedding', json={**PROFILE_DEFAULTS['embedding'], 'api_key': sentinels[1]}).status_code == 403
        login(client)
        assert client.get('/api/llm-config').json()['ttl_minutes'] == 30
        llm = {'api_key': sentinels[0], 'base_url': 'https://api.openai.com/v1', 'model': 'test', 'ttl_minutes': 1500}
        assert client.post('/api/llm-config', json=llm).status_code == 200
        assert client.get('/api/application-config').json()['llm_key_ttl_minutes'] == 1500
        assert client.get('/api/llm-config').json()['remaining_formatted'].startswith('1 / ')
        for kind, secret in zip(['embedding', 'voice'], sentinels[1:]):
            defaults = client.get(f'/api/model-config/{kind}').json()
            for name, expected in PROFILE_DEFAULTS[kind].items(): assert defaults[name] == expected
            payload = {**PROFILE_DEFAULTS[kind], 'api_key': secret, 'ttl_minutes': 90}
            if kind == 'embedding': payload.update(model='replacement-embedding', dimensions=512)
            else: payload.update(transcription_model='whisper-1', tts_model='tts-1', voice='nova')
            assert client.post(f'/api/model-config/{kind}', json=payload).status_code == 200
            saved = client.get(f'/api/model-config/{kind}?reveal=true').json()
            assert saved['api_key'] == secret and saved['ttl_minutes'] == 90
            for field in PROFILE_DEFAULTS[kind]: assert saved[field] == payload[field]
            assert saved['remaining_seconds'] <= 5400 and saved['remaining_seconds'] > 5390
            assert client.get(f'/api/model-config/{kind}').json()['api_key'] == '********'
        # Inspect all stored SQL text and the raw file, including WAL/page remnants.
        config = client.get('/api/application-config').text
        assert all(key not in config for key in sentinels)
        assert all(key not in str(client.cookies) for key in sentinels)
        assert client.patch(f"/api/users/{user['id']}", json={'role': 'auditor', 'comment': ''}).status_code == 200
        login(client, 'profile-auditor', 'personal-password')
        for kind in ['embedding', 'voice']:
            masked = client.get(f'/api/model-config/{kind}?reveal=true')
            assert masked.json()['api_key'] == '********' and masked.json()['read_only']
            assert all(key not in masked.text for key in sentinels)
            assert client.delete(f'/api/model-config/{kind}').status_code == 403
            assert client.post(f'/api/model-config/{kind}', json={**PROFILE_DEFAULTS[kind], 'api_key': 'other-key'}).status_code == 403
        login(client)
        app.state.auxiliary_credentials['embedding'].entries['shared'].touched -= 5401
        assert not client.get('/api/model-config/embedding').json()['configured']
        assert client.get('/api/model-config/voice').json()['configured']
        assert client.delete('/api/model-config/voice').status_code == 200
        assert client.get('/api/llm-status').json()['configured']
    with sqlite3.connect(tmp_path / 'profiles.db') as conn:
        dump = '\n'.join(conn.iterdump())
        assert all(key not in dump for key in sentinels)
    assert all(key.encode() not in (tmp_path / 'profiles.db').read_bytes() for key in sentinels)
    with TestClient(create_app(settings)) as client:
        login(client)
        assert not client.get('/api/llm-status').json()['configured']
        assert client.get('/api/llm-config').json()['ttl_minutes'] == 1500
        for kind in ['embedding', 'voice']:
            assert not client.get(f'/api/model-config/{kind}').json()['configured']
            assert client.get(f'/api/model-config/{kind}?reveal=true').json()['api_key'] == ''
