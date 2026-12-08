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
            ('мастер-1', '@master-1'), ('мастер-2', '@master-2'),
        ]
        assert 'master-directory' in admin.get('/').text


def role(admin, login, role_name):
    user = next(user for user in admin.get('/api/users').json() if user['login'] == login)
    response = admin.patch(f"/api/users/{user['id']}",
                           json={'role': role_name, 'comment': '', 'context': ''})
    assert response.status_code == 200, response.text
    return user['id']


def ids(client, recipient='all'):
    response = client.get('/api/workshop-dialogs', params={'recipient': recipient})
    assert response.status_code == 200, response.text
    return {row['conversation_id'] for row in response.json()}


def start(client, **recipient):
    response = client.post('/api/workshop-dialogs', json=recipient)
    assert response.status_code == 201, response.text
    return '/api/workshop-dialogs/' + response.json()['conversation_id']


def test_master_conversation_and_permissions(tmp_path):
    settings = settings_for(tmp_path)
    app = create_app(settings)
    with TestClient(app) as customer:
        customer_credentials = add_user(customer, 'customer')
        second_customer = TestClient(app)
        add_user(second_customer, 'another-customer')
        master = TestClient(app)
        add_user(master, 'master-account')
        other_master = TestClient(app)
        add_user(other_master, 'other-master')
        admin = admin_client(app)

        assert 'workshop-recipient' in customer.get('/').text
        assert 'master-directory' not in customer.get('/').text
        assert customer.post('/api/masters', json={'name': 'Forbidden'}).status_code == 403
        assert TestClient(app).get('/api/workshop-dialogs').status_code == 401
        master_id = role(admin, 'master-account', 'master')
        other_master_id = role(admin, 'other-master', 'master')
        choices = customer.get('/api/workshop-recipients').json()['start']
        assert choices == [{'value': f'user-{master_id}', 'name': 'master-account'},
                           {'value': f'user-{other_master_id}', 'name': 'other-master'}]
        assert master.get('/api/workshop-recipients').json() == {'start': [], 'filter': []}
        assert customer.post('/api/workshop-dialogs', json={'master_id': 1}).status_code == 404
        assert master.post('/api/workshop-dialogs', json={'master_user_id': other_master_id}).status_code == 403

        path = start(customer, master_user_id=master_id)
        cid = path.rsplit('/', 1)[-1]
        second_path = start(second_customer, master_user_id=master_id)
        other_path = start(customer, master_user_id=other_master_id)
        assert customer.post(path + '/messages', json={'message': 'Можно заменить ленту?'}).status_code == 201
        assert other_master.get(path).status_code == 404
        assert master.get(other_path).status_code == 404
        assert second_customer.get(path).status_code == 404
        assert second_customer.post(path + '/messages', json={'message': 'Forbidden'}).status_code == 404
        assert admin.post(path + '/messages', json={'message': 'Read only'}).status_code == 403
        assert master.post(path + '/messages', json={'message': 'Да, принесите шляпу.'}).status_code == 201
        assert [message['role'] for message in customer.get(path).json()['messages']] == ['user', 'master']

        clients = master.get('/api/workshop-recipients').json()['filter']
        assert [entry['name'] for entry in clients] == ['another-customer', 'customer']
        assert ids(master, clients[0]['value']) == {second_path.rsplit('/', 1)[-1]}
        assert ids(master, clients[1]['value']) == {cid}
        assert {cid, second_path.rsplit('/', 1)[-1]} <= ids(master)
        assert other_path.rsplit('/', 1)[-1] not in ids(master)
        assert cid in ids(admin, f'user-{master_id}')
        assert cid not in ids(admin, f'user-{other_master_id}')
        assert [choice['name'] for choice in admin.get('/api/workshop-recipients').json()['filter']] == [
            'master-account', 'other-master', 'мастер-1', 'мастер-2',
        ]

        llm_path = start(master)
        assert llm_path.rsplit('/', 1)[-1] in ids(master, 'llm')
        assert master.post('/api/chat', json={'message': 'Какой режим работы вашей мастерской ?'}).status_code == 200
        role(admin, 'customer', 'master')
        assert master.get(path).status_code == 404
        assert cid not in ids(master)
        role(admin, 'customer', 'client')
        role(admin, 'master-account', 'client')
        assert master.get(path).status_code == 404
        assert customer.get(path).status_code == 200

    with TestClient(create_app(settings)) as customer:
        assert customer.post('/api/auth/login', json=customer_credentials).status_code == 200
        assert customer.get(path).json()['messages'][-1]['content'] == 'Да, принесите шляпу.'


def test_default_dialogs_are_shared_by_administrators(tmp_path):
    app = create_app(settings_for(tmp_path))
    with TestClient(app) as customer:
        add_user(customer, 'customer')
        bootstrap = admin_client(app)
        first = TestClient(app)
        add_user(first, 'first-admin')
        role(bootstrap, 'first-admin', 'admin')
        second = TestClient(app)
        add_user(second, 'second-admin')
        role(first, 'second-admin', 'admin')
        assert customer.get('/api/workshop-recipients').json()['start'] == [
            {'value': '1', 'name': 'мастер-1'}, {'value': '2', 'name': 'мастер-2'},
        ]
        path = start(customer, master_id=1)
        cid = path.rsplit('/', 1)[-1]
        for admin in (first, second):
            assert ids(admin, '1') == {cid}
            assert ids(admin, '2') == set()
            assert admin.post(path + '/messages', json={'message': 'Ответ администратора'}).status_code == 201
        assert len(customer.get(path).json()['messages']) == 2

        worker = TestClient(app)
        add_user(worker, 'worker')
        role(first, 'worker', 'master')
        assert worker.get(path).status_code == 404
        assert first.post(path + '/messages', json={'message': 'Переписка сохранена'}).status_code == 201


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
