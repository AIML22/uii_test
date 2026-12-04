from fastapi.testclient import TestClient
from app.config import Settings
from app.main import create_app
from app.presentation import DEFAULT_INTERFACE_TEXTS
from app.llm import system_prompt


def test_interface_copy_defaults_edits_permissions_and_persistence(tmp_path):
    settings = Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/copy.db')
    with TestClient(create_app(settings)) as client:
        client.post('/api/auth/login', json={'login': 'admin', 'password': 'admin12345'})
        config = client.get('/api/application-config').json()
        assert config['interface_texts'] == DEFAULT_INTERFACE_TEXTS
        values = {key: f'Новый текст {index}' for index, key in enumerate(DEFAULT_INTERFACE_TEXTS)}
        values['header_tagline'] = '<script>copy_only_marker</script>'
        values['footer_tagline'] = ''
        config['interface_texts'] = values
        assert client.put('/api/application-config', json=config).status_code == 200
        page = client.get('/').text
        assert '&lt;script&gt;copy_only_marker&lt;/script&gt;' in page
        assert '<script>copy_only_marker</script>' not in page
        for key, value in values.items():
            if key not in ('header_tagline', 'footer_tagline'):
                assert value in page
        assert 'copy_only_marker' not in system_prompt(config)
        # An older client without the new section cannot erase configured copy.
        old = dict(config); old.pop('interface_texts')
        assert client.put('/api/application-config', json=old).status_code == 200
        assert client.get('/api/application-config').json()['interface_texts'] == values
        invalid = dict(config, interface_texts=dict(values, header_eyebrow='x' * 501))
        assert client.put('/api/application-config', json=invalid).status_code == 422
        auditor = client.post('/api/auth/register', json={'login': 'copy-auditor', 'password': 'personal-password'}).json()['user']
        assert client.put('/api/application-config', json=config).status_code == 403
        client.post('/api/auth/login', json={'login': 'admin', 'password': 'admin12345'})
        assert client.patch(f"/api/users/{auditor['id']}", json={'role': 'auditor', 'comment': '', 'context': ''}).status_code == 200
        client.post('/api/auth/login', json={'login': 'copy-auditor', 'password': 'personal-password'})
        assert client.get('/api/application-config').json()['interface_texts'] == values
        assert client.put('/api/application-config', json=config).status_code == 403
    with TestClient(create_app(settings)) as client:
        assert 'Новый текст 0' in client.get('/').text
        client.post('/api/auth/login', json={'login': 'admin', 'password': 'admin12345'})
        assert client.get('/api/application-config').json()['interface_texts'] == values
