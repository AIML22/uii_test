from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def settings_for(tmp_path):
    return Settings(database_url=f'sqlite+aiosqlite:///{tmp_path}/masters.db')


def add_user(client, login):
    credentials = {'login': login, 'password': 'test-password-567'}
    response = client.post('/api/auth/register', json=credentials)
    assert response.status_code == 200, response.text
    return credentials


def admin_client(app):
    client = TestClient(app)
    response = client.post('/api/auth/login', json={'login': 'admin', 'password': 'admin12345'})
    assert response.status_code == 200, response.text
    return client


def test_default_master_directory(tmp_path):
    app = create_app(settings_for(tmp_path))
    with TestClient(app):
        admin = admin_client(app)
        masters = admin.get('/api/masters').json()
        assert [(m['name'], m['tag']) for m in masters] == [
            ('мастер-1', '@master-1'), ('мастер-3', '@master-3'),
        ]
        assert 'master-directory' in admin.get('/').text


def test_master_conversation_and_permissions(tmp_path):
    settings = settings_for(tmp_path)
    app = create_app(settings)
    with TestClient(app) as customer:
        customer_credentials = add_user(customer, 'customer')
        master = TestClient(app)
        add_user(master, 'master-account')
        stranger = TestClient(app)
        add_user(stranger, 'stranger')
        admin = admin_client(app)

        assert 'workshop-recipient' in customer.get('/').text
        assert 'master-directory' not in customer.get('/').text
        assert stranger.post('/api/masters', json={'name': 'Forbidden'}).status_code == 403
        assert TestClient(app).get('/api/workshop-dialogs').status_code == 401
        created = customer.post('/api/workshop-dialogs', json={'master_id': 1})
        assert created.status_code == 201, created.text
        cid = created.json()['conversation_id']
        path = f'/api/workshop-dialogs/{cid}'
        assert customer.get(path).json()['assigned'] is False
        assert customer.post(path + '/messages', json={'message': 'Можно заменить ленту?'}).status_code == 201
        assert master.get(path).status_code == 404

        assert admin.put('/api/masters/1', json={'name': 'Анна Мастерова', 'info': '+70000000000',
                                                'account_login': 'master-account'}).status_code == 200
        assert master.get('/api/workshop-dialogs').json()[0]['conversation_id'] == cid
        assert master.post(path + '/messages', json={'message': 'Да, принесите шляпу.'}).status_code == 201
        assert stranger.get(path).status_code == 404
        assert stranger.post(path + '/messages', json={'message': 'Forbidden'}).status_code == 404
        assert admin.post(path + '/messages', json={'message': 'Read only'}).status_code == 403
        assert [message['role'] for message in customer.get(path).json()['messages']] == ['user', 'master']
        assert admin.get('/api/workshop-dialogs?recipient=1').json()[0]['conversation_id'] == cid
        assert admin.get('/api/workshop-dialogs?recipient=2').json() == []

        llm_dialog = customer.post('/api/workshop-dialogs', json={'master_id': None})
        assert llm_dialog.status_code == 201
        assert llm_dialog.json()['conversation_id'] in {
            row['conversation_id'] for row in admin.get('/api/workshop-dialogs?recipient=llm').json()
        }
        assert customer.post('/api/chat', json={'message': 'Какой режим работы вашей мастерской ?'}).status_code == 200
        assert admin.delete('/api/masters/1').status_code == 200
        assert customer.post('/api/workshop-dialogs', json={'master_id': 1}).status_code == 404

    with TestClient(create_app(settings)) as customer:
        assert customer.post('/api/auth/login', json=customer_credentials).status_code == 200
        assert customer.get(path).json()['messages'][-1]['content'] == 'Да, принесите шляпу.'
        assert [master['id'] for master in customer.get('/api/masters').json()] == [2]


def test_master_tag_in_faq_and_interface(tmp_path):
    with TestClient(create_app(settings_for(tmp_path))) as admin:
        assert admin.post('/api/auth/login', json={'login': 'admin', 'password': 'admin12345'}).status_code == 200
        response = admin.post('/api/masters', json={'name': 'Мария', 'info': '+71111111111'})
        assert response.status_code == 201
        master_id = response.json()['id']
        tag = f'@master-{master_id}'
        config = admin.get('/api/application-config').json()
        config['contacts'] = tag
        config['questions'] = [{'question': 'Как связаться с мастером?', 'answer': f'Звоните: {tag}'}]
        assert admin.put('/api/application-config', json=config).status_code == 200
        page = admin.get('/')
        assert 'Мария — +71111111111' in page.text
        answer = admin.post('/api/chat', json={'message': 'Как связаться с мастером?'}).json()
        assert answer['answer'] == 'Звоните: Мария — +71111111111'
