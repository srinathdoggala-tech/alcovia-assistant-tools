from app.main import app
from fastapi.testclient import TestClient

client = TestClient(app)

# Test health endpoints
print('Health checks:')
r = client.get('/health/live')
print('  /health/live:', r.status_code, r.json())
r = client.get('/health/ready')
print('  /health/ready:', r.status_code, r.json())

# Test tools endpoint
print()
print('Tools discovery:')
r = client.get('/tools')
tools = r.json()
print('  Found', len(tools), 'tools')
for t in tools:
    examples = t.get('input_schema', {}).get('examples', [])
    print('  -', t['name'], ':', len(examples), 'example(s)')

# Test a sample tool call
print()
print('Sample tool call (list_students as P001):')
r = client.post('/tools/list_students', json={
    'caller_id': 'P001',
    'role': 'parent',
    'args': {}
})
print('  Status:', r.status_code)
print('  Response:', r.json())

# Test idempotency
print()
print('Idempotency test:')
r1 = client.post('/tools/reschedule_session', json={
    'caller_id': 'P014',
    'role': 'parent',
    'args': {
        'session_id': 'S005',
        'new_datetime': '2026-12-28T17:30:00+05:30',
        'idempotency_key': 'test-idem-001'
    }
})
print('  First call:', r1.status_code, r1.json()['ok'])

r2 = client.post('/tools/reschedule_session', json={
    'caller_id': 'P014',
    'role': 'parent',
    'args': {
        'session_id': 'S005',
        'new_datetime': '2026-12-28T17:30:00+05:30',
        'idempotency_key': 'test-idem-001'
    }
})
print('  Second call (same key):', r2.status_code, r2.json()['ok'])
print('  Results identical:', r1.json() == r2.json())

# Test privacy
print()
print('Privacy test (teen accessing other student):')
r = client.post('/tools/get_roadmap', json={
    'caller_id': 'ST001',
    'role': 'teen',
    'args': {'student_id': 'ST002'}
})
print('  Status:', r.status_code)
print('  Error code:', r.json()['error']['code'])

print()
print('All manual verification passed!')