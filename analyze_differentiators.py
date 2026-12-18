differentiators = [
    {'id': 'observability', 'name': 'Production-Grade Observability Stack', 'impact': 'Shows production mindset', 'effort': 'medium', 'alignment': 'high', 'differentiation': 'high'},
    {'id': 'api_docs', 'name': 'Interactive API Documentation (OpenAPI/Swagger)', 'impact': 'Model can USE the tools', 'effort': 'low', 'alignment': 'high', 'differentiation': 'high'},
    {'id': 'rate_limiting', 'name': 'Adaptive Rate Limiting', 'impact': 'Addresses security review', 'effort': 'low', 'alignment': 'high', 'differentiation': 'medium'},
    {'id': 'idempotency', 'name': 'Idempotency Keys for All Mutations', 'impact': 'Addresses actions are real', 'effort': 'low', 'alignment': 'high', 'differentiation': 'high'},
    {'id': 'webhooks', 'name': 'Webhook Notifications', 'impact': 'Event-driven architecture', 'effort': 'medium', 'alignment': 'medium', 'differentiation': 'high'},
    {'id': 'property_testing', 'name': 'Property-Based Testing with Hypothesis', 'impact': 'Advanced testing maturity', 'effort': 'medium', 'alignment': 'high', 'differentiation': 'very high'},
    {'id': 'graceful_shutdown', 'name': 'Graceful Shutdown with Signal Handling', 'impact': 'Production ops maturity', 'effort': 'low', 'alignment': 'medium', 'differentiation': 'medium'},
    {'id': 'config_management', 'name': 'Type-Safe Config with Pydantic Settings', 'impact': 'Config best practices', 'effort': 'low', 'alignment': 'medium', 'differentiation': 'medium'},
    {'id': 'mutation_testing', 'name': 'Mutation Testing Integration', 'impact': 'Proves test suite quality', 'effort': 'low', 'alignment': 'high', 'differentiation': 'very high'},
    {'id': 'data_validation', 'name': 'Automated Data Quality Checks', 'impact': 'Data engineering awareness', 'effort': 'low', 'alignment': 'high', 'differentiation': 'medium'},
]

for d in differentiators:
    print(d['id'] + ': ' + d['name'] + ' - diff=' + d['differentiation'] + ', effort=' + d['effort'] + ', alignment=' + d['alignment'])

print()
print('Top 5 Recommendations:')
top5 = ['property_testing', 'mutation_testing', 'idempotency', 'api_docs', 'observability']
for i, tid in enumerate(top5, 1):
    d = next(x for x in differentiators if x['id'] == tid)
    print(str(i) + '. ' + d['name'] + ' (' + tid + ')')
    print('   Why: ' + d['impact'])
    print('   Effort: ' + d['effort'] + ' | Alignment: ' + d['alignment'] + ' | Differentiation: ' + d['differentiation'])
    print()